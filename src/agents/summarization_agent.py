# src/agents/summarization_agent.py
# ─────────────────────────────────────────────────────────────────────────────
# Summarization Agent — reads the extracted Markdown and uses Gemini to
# dynamically discover and extract ALL meaningful fields present in the document.
#
# Output: DynamicInvoiceResult (fixed metadata envelope + free-form fields dict)
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

from google import genai
from google.genai import types
from dotenv import load_dotenv
from json_repair import repair_json

from src.models.state import InvoiceState
from src.models.invoice_data import DynamicInvoiceResult, ExtractionMetadata
from src.utils.result_utils import write_result_json
from src.constants import (
    GEMINI_MODEL,
    SUMMARIZATION_MAX_OUTPUT_TOKENS,
    SUMMARIZATION_TEMPERATURE,
    RETRY_DELAYS,
    RESULTS_OUTPUT_DIR,
    GROUNDING_TOKEN_MATCH_RATIO,
    GROUNDING_LONG_VALUE_MIN_LEN,
    GROUNDING_MIN_VALUE_LEN,
)
from .prompts import SYSTEM_PROMPT

load_dotenv()

logger = logging.getLogger(__name__)

_RESULTS_DIR = RESULTS_OUTPUT_DIR

# Retry delays imported from src.constants.RETRY_DELAYS


def _extract_json(raw: str) -> dict[str, Any]:
    """
    Parse JSON from an LLM response, handling:
      - Clean JSON (direct parse)
      - Markdown code fences (```json ... ```)
      - Truncated / malformed JSON (repaired via json-repair)

    Args:
        raw: Raw LLM response string.

    Returns:
        Parsed dict with 'metadata' and 'fields' keys.

    Raises:
        ValueError: If even json-repair cannot produce a parseable object.
    """
    text = raw.strip()

    # Strip markdown fences if present
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)
    text = text.strip()

    # Direct parse (fast path — clean JSON)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # json-repair handles truncated / malformed JSON automatically
    logger.debug("Direct JSON parse failed; attempting json-repair.")
    try:
        repaired = repair_json(text, return_objects=True)
        if isinstance(repaired, dict):
            logger.info("json-repair successfully recovered the JSON.")
            return repaired
        raise ValueError(f"json-repair returned unexpected type: {type(repaired)}")
    except Exception as exc:
        raise ValueError(
            f"Could not extract valid JSON from LLM response:\n{raw[:400]}"
        ) from exc


def _normalise_for_search(text: str) -> str:
    """Collapse whitespace and lowercase a string for presence checking."""
    return re.sub(r"\s+", " ", str(text)).strip().lower()


def _verify_against_markdown(
    fields: dict[str, Any],
    markdown: str,
) -> tuple[dict[str, Any], int]:
    """
    Post-extraction grounding verifier.

    Walks every scalar leaf value in the extracted fields dict and checks
    that it appears (case-insensitively) somewhere in the source markdown.
    Values not found in the markdown are replaced with "[UNVERIFIED]".

    Skips:
      - None values
      - Sentinel strings: "[UNREADABLE]", "[UNVERIFIED]"
      - Very short values (≤ 2 chars) — too ambiguous to verify

    Args:
        fields: The 'fields' dict returned by the LLM.
        markdown: The full Markdown used as extraction source.

    Returns:
        A tuple of (verified_fields_dict, number_of_unverified_values).
    """
    md_norm = _normalise_for_search(markdown)
    unverified: list[str] = []

    def _check(val: Any, path: str) -> Any:
        if val is None:
            return val
        if isinstance(val, dict):
            return {k: _check(v, f"{path}.{k}") for k, v in val.items()}
        if isinstance(val, list):
            return [_check(item, f"{path}[{i}]") for i, item in enumerate(val)]

        val_str = str(val).strip()

        # Skip sentinels and edge cases
        if val_str in ("", "[UNREADABLE]", "[UNVERIFIED]", "null", "true", "false"):
            return val
        if len(val_str) <= GROUNDING_MIN_VALUE_LEN:
            return val

        val_norm = _normalise_for_search(val_str)

        # ── 1. Full substring match ──────────────────────────────────────────
        if val_norm in md_norm:
            return val

        # ── 2. Partial match for long values (>GROUNDING_LONG_VALUE_MIN_LEN chars): first 60% must be present
        if len(val_norm) > GROUNDING_LONG_VALUE_MIN_LEN:
            chunk = val_norm[: int(len(val_norm) * 0.6)]
            if chunk in md_norm:
                return val

        # ── 3. Resilient Numeric Check ────────────────────────────────────────
        # A value is numeric if it contains only digits, spaces, and numeric/currency/percent symbols.
        stripped_numeric = re.sub(r"[\d.,\s$£€₹+%\-]", "", val_str)
        is_numeric = (len(stripped_numeric) == 0)

        if is_numeric:
            val_clean = re.sub(r"[^\d.,+-]", "", val_str).strip()
            if val_clean:
                val_no_commas = val_clean.replace(",", "")
                md_no_commas = md_norm.replace(",", "")
                
                # Direct check without commas
                if val_no_commas in md_no_commas:
                    return val
                # Strip decimal .00
                if val_no_commas.endswith(".00") and val_no_commas[:-3] in md_no_commas:
                    return val
                # Add decimal .00
                if (val_no_commas + ".00") in md_no_commas:
                    return val
                # Word boundary check for short standalone integers (e.g. "4")
                if re.fullmatch(r"\d+", val_no_commas):
                    if re.search(r"\b" + re.escape(val_no_commas) + r"\b", md_no_commas):
                        return val

        # ── 4. Token-based Check for text (handles column interleaving) ──────
        if not is_numeric:
            # Extract alphanumeric tokens of length >= 3
            tokens = re.findall(r"[a-z0-9]{3,}", val_norm)
            if tokens:
                matched_tokens = sum(1 for t in tokens if t in md_norm)
                ratio = matched_tokens / len(tokens)
                if ratio >= GROUNDING_TOKEN_MATCH_RATIO:
                    logger.info(
                        "[Verifier] Token-based match succeeded (ratio %.2f) for path=%s: '%s'",
                        ratio, path, val_str[:80],
                    )
                    return val

        # Not found — flag it
        logger.warning(
            "[Verifier] NOT FOUND in markdown → [UNVERIFIED]  path=%s  value='%s'",
            path, val_str[:80],
        )
        unverified.append(path)
        return "[UNVERIFIED]"

    verified = {k: _check(v, k) for k, v in fields.items()}

    if unverified:
        logger.warning(
            "[Verifier] %d value(s) flagged as unverified: %s",
            len(unverified), unverified,
        )
    else:
        logger.info("[Verifier] All values grounded in source markdown. ✅")

    return verified, len(unverified)


def _call_gemini(markdown_content: str, schema_prompt: Optional[str] = None, attempt: int = 1) -> dict[str, Any]:
    """
    Call Gemini with the Markdown content and return the parsed JSON dict.

    Uses max_output_tokens=65536 to prevent mid-JSON truncation on large
    insurance/multi-page documents.

    Args:
        markdown_content: Full invoice Markdown.
        attempt: Current attempt number (for logging).

    Returns:
        Parsed dict with 'metadata' and 'fields' keys.

    Raises:
        Exception: On API error or JSON parse failure.
    """
    api_key = os.getenv("GEMINI_API")
    if not api_key:
        raise EnvironmentError("GEMINI_API environment variable is not set.")

    client = genai.Client(api_key=api_key)

    prompt = f"{SYSTEM_PROMPT}\n\n"
    if schema_prompt:
        prompt += (
            "IMPORTANT USER SCHEMA REQUEST:\n"
            "The user has provided a custom instruction for extraction. "
            "You MUST strictly extract ONLY the fields/columns specified in this request. "
            "Do NOT dynamically discover or extract any other sections, tables, or fields that are outside the scope of this request.\n"
            f"User request: {schema_prompt}\n\n"
        )
    prompt += f"---\n\nInvoice Markdown:\n\n{markdown_content}"

    logger.info("[Summarization] Calling Gemini (attempt %d)...", attempt)
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            max_output_tokens=SUMMARIZATION_MAX_OUTPUT_TOKENS,
            temperature=SUMMARIZATION_TEMPERATURE,
        ),
    )

    raw_text = response.text or ""
    logger.debug("[Summarization] Raw LLM response (%d chars).", len(raw_text))

    return _extract_json(raw_text)


def summarization_node(state: InvoiceState) -> InvoiceState:
    """
    LangGraph node: call Gemini with extracted Markdown and parse the
    dynamic invoice data into a DynamicInvoiceResult.

    Retries once on failure. On second failure, returns a minimal result
    with confidence=low and empty fields.

    Args:
        state: Current InvoiceState (must have markdown_content set).

    Returns:
        Updated InvoiceState with extracted_data and status = "summarized".
    """
    if state.status == "failed":
        logger.warning("[Summarization] Skipping — pipeline already in failed state.")
        return state

    if not state.markdown_content:
        error_msg = "Summarization Agent called without markdown_content being set."
        logger.error("[Summarization] %s", error_msg)
        return state.model_copy(update={"error": error_msg, "status": "failed"})

    # ── LLM call with exponential-backoff retries ─────────────────────────────
    raw_dict: dict[str, Any] | None = None
    last_error: str = ""
    max_attempts = len(RETRY_DELAYS) + 1  # e.g. delays=[10,30,60] → 4 attempts

    for attempt in range(1, max_attempts + 1):
        try:
            raw_dict = _call_gemini(
                state.markdown_content,
                schema_prompt=state.schema_prompt,
                attempt=attempt,
            )
            break  # success
        except Exception as exc:
            last_error = str(exc)
            logger.warning(
                "[Summarization] Attempt %d/%d failed: %s",
                attempt, max_attempts, exc,
            )
            if attempt < max_attempts:
                delay = RETRY_DELAYS[attempt - 1]
                logger.info(
                    "[Summarization] Waiting %ds before retry...", delay
                )
                time.sleep(delay)

    # ── Build DynamicInvoiceResult ─────────────────────────────────────────────
    if raw_dict:
        try:
            metadata_raw = raw_dict.get("metadata", {})
            metadata = ExtractionMetadata(
                document_type=metadata_raw.get("document_type", "unknown"),
                extraction_confidence=metadata_raw.get("extraction_confidence", "low"),
                notes=metadata_raw.get("notes"),
            )
            raw_fields = raw_dict.get("fields", {})

            # ── Grounding verification ────────────────────────────────────────────
            fields, unverified_count = _verify_against_markdown(
                raw_fields, state.markdown_content
            )
            if unverified_count > 0:
                note = metadata.notes or ""
                metadata = metadata.model_copy(update={
                    "notes": (
                        (note + " | " if note else "")
                        + f"{unverified_count} value(s) could not be grounded "
                          f"in source — marked [UNVERIFIED]."
                    )
                })
            # ──────────────────────────────────────────────────────────

            result = DynamicInvoiceResult(metadata=metadata, fields=fields)
            logger.info(
                "[Summarization] Extracted %d section(s) with confidence=%s.",
                len(fields),
                metadata.extraction_confidence,
            )
        except Exception as exc:
            logger.error("[Summarization] Failed to build result model: %s", exc)
            result = DynamicInvoiceResult(
                metadata=ExtractionMetadata(
                    document_type="unknown",
                    extraction_confidence="low",
                    notes=f"Model construction failed: {exc}",
                ),
                fields={},
            )
    else:
        logger.error(
            "[Summarization] All attempts failed. Returning empty result. Last error: %s",
            last_error,
        )
        result = DynamicInvoiceResult(
            metadata=ExtractionMetadata(
                document_type="unknown",
                extraction_confidence="low",
                notes=f"LLM extraction failed after 2 attempts: {last_error}",
            ),
            fields={},
        )

    # ── Write JSON result to disk ─────────────────────────────────────────────
    output_path = f"{_RESULTS_DIR}/{state.invoice_name}.json"
    try:
        write_result_json(result, output_path)
    except Exception as exc:
        logger.warning("[Summarization] Could not write result JSON: %s", exc)

    return state.model_copy(
        update={
            "extracted_data": result.model_dump(),
            "status": "summarized",
        }
    )
