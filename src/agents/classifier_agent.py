# src/agents/classifier_agent.py
# ─────────────────────────────────────────────────────────────────────────────
# Classifier Agent — determines which of the three PDF categories applies.
#
# Classification logic (heuristic-first, LLM fallback):
#   1. Probe text via pdfplumber.  If < 50 chars → "scanned"
#   2. If text is present, check for tables.  If found → "plain_text_with_tables"
#   3. Otherwise → "plain_text"
#   4. If the heuristic is ambiguous (50-150 chars of text, no tables found),
#      fall back to a Gemini LLM call with the text sample.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
import os
from typing import Literal

from google import genai
from google.genai import types
from dotenv import load_dotenv

from src.models.state import InvoiceState
from src.utils.pdf_utils import probe_text, has_tables, validate_pdf
from src.constants import (
    GEMINI_MODEL,
    CLASSIFIER_MAX_OUTPUT_TOKENS,
    CLASSIFIER_TEMPERATURE,
    SCANNED_TEXT_THRESHOLD,
    AMBIGUOUS_TEXT_THRESHOLD,
    PROBE_TEXT_MAX_CHARS,
)
from .prompts import CLASSIFIER_PROMPT

load_dotenv()

logger = logging.getLogger(__name__)

DocumentType = Literal["scanned", "plain_text", "plain_text_with_tables"]

# Thresholds imported from src.constants:
#   SCANNED_TEXT_THRESHOLD, AMBIGUOUS_TEXT_THRESHOLD


def _call_llm_classifier(text_sample: str) -> DocumentType:
    """
    Ask Gemini to classify the document type from a text sample.

    Falls back to "plain_text" if the LLM call fails or returns an unexpected label.
    """
    api_key = os.getenv("GEMINI_API")
    if not api_key:
        logger.warning("GEMINI_API not set; defaulting to 'plain_text'.")
        return "plain_text"

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=f"{CLASSIFIER_PROMPT}\n\nText sample:\n\"\"\"\n{text_sample}\n\"\"\"",
            config=types.GenerateContentConfig(
                max_output_tokens=CLASSIFIER_MAX_OUTPUT_TOKENS,
                temperature=CLASSIFIER_TEMPERATURE,
            ),
        )
        label = (response.text or "").strip().strip('"').lower().replace(" ", "_")
        valid: set[str] = {"scanned", "plain_text", "plain_text_with_tables"}
        if label in valid:
            logger.info("[Classifier] LLM classified as: %s", label)
            return label  # type: ignore[return-value]
        else:
            logger.warning(
                "[Classifier] LLM returned unexpected label '%s'; defaulting to 'plain_text'.",
                label,
            )
            return "plain_text"
    except Exception as exc:
        logger.error("[Classifier] LLM call failed: %s; defaulting to 'plain_text'.", exc)
        return "plain_text"


def classifier_node(state: InvoiceState) -> InvoiceState:
    """
    LangGraph node: classify the PDF document type and update state.

    Args:
        state: Current InvoiceState.

    Returns:
        Updated InvoiceState with `document_type` and `status = "classified"`.
    """
    logger.info("[Classifier] Processing: %s", state.pdf_path)

    try:
        validate_pdf(state.pdf_path)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("[Classifier] Validation failed: %s", exc)
        return state.model_copy(update={"error": str(exc), "status": "failed"})

    # ── Heuristic classification ───────────────────────────────────────────────
    text_sample = probe_text(state.pdf_path, max_chars=PROBE_TEXT_MAX_CHARS)
    char_count = len(text_sample.strip())

    logger.info("[Classifier] Probed text: %d chars.", char_count)

    if char_count < SCANNED_TEXT_THRESHOLD:
        doc_type: DocumentType = "scanned"
        logger.info("[Classifier] Heuristic → scanned (text too short).")
    else:
        # Check for tables in the native text
        tables_found = has_tables(state.pdf_path)
        if tables_found:
            doc_type = "plain_text_with_tables"
            logger.info("[Classifier] Heuristic → plain_text_with_tables.")
        elif char_count < AMBIGUOUS_TEXT_THRESHOLD:
            # Ambiguous — short text but no tables detected; ask LLM
            logger.info(
                "[Classifier] Ambiguous (%d chars, no tables); calling LLM.", char_count
            )
            doc_type = _call_llm_classifier(text_sample)
        else:
            doc_type = "plain_text"
            logger.info("[Classifier] Heuristic → plain_text.")

    return state.model_copy(
        update={"document_type": doc_type, "status": "classified"}
    )
