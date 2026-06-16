# src/agents/extraction_agent.py
# ─────────────────────────────────────────────────────────────────────────────
# Extraction Agent — dynamically selects and invokes the correct extraction tool
# based on the document_type set by the Classifier Agent.
#
# Tool dispatch table:
#   scanned                → Tool A: ocr_extract_tool
#   plain_text             → Tool B: markitdown_extract_tool
#   plain_text_with_tables → Tool C: table_aware_extract_tool
#
# This agent makes NO LLM calls. It is a pure deterministic tool dispatcher.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
import os
from typing import Callable

from src.models.state import InvoiceState
from src.tools.ocr_extract_tool import ocr_extract_tool, OCRExtractionError
from src.tools.markitdown_extract_tool import markitdown_extract_tool, MarkItDownExtractionError
from src.tools.table_aware_extract_tool import table_aware_extract_tool, TableExtractionError
from src.constants import MARKDOWN_OUTPUT_DIR

logger = logging.getLogger(__name__)

# Output directory sourced from src.constants (respects MARKDOWN_OUTPUT_DIR env var)
_OUTPUT_DIR = MARKDOWN_OUTPUT_DIR

# ── Tool Registry ─────────────────────────────────────────────────────────────
# Maps document_type → (tool_function, friendly_name)
_TOOL_REGISTRY: dict[str, tuple[Callable[..., tuple[str, str]], str]] = {
    "scanned": (ocr_extract_tool, "Tool A (OCR)"),
    "plain_text": (markitdown_extract_tool, "Tool B (markitdown)"),
    "plain_text_with_tables": (table_aware_extract_tool, "Tool C (table-aware)"),
}


def extraction_node(state: InvoiceState) -> InvoiceState:
    """
    LangGraph node: select and invoke the appropriate extraction tool.

    Reads `state.document_type` to select the tool, runs it, and writes the
    resulting Markdown file. Updates state with markdown_path, markdown_content,
    and status = "extracted".

    Args:
        state: Current InvoiceState (must have document_type set).

    Returns:
        Updated InvoiceState with extraction results, or status = "failed".
    """
    if state.status == "failed":
        logger.warning("[Extraction] Skipping — pipeline already in failed state.")
        return state

    if not state.document_type:
        error_msg = "Extraction Agent called without document_type being set."
        logger.error("[Extraction] %s", error_msg)
        return state.model_copy(update={"error": error_msg, "status": "failed"})

    tool_fn, tool_name = _TOOL_REGISTRY.get(
        state.document_type,
        (None, "unknown"),
    )

    if tool_fn is None:
        error_msg = f"No tool registered for document_type='{state.document_type}'."
        logger.error("[Extraction] %s", error_msg)
        return state.model_copy(update={"error": error_msg, "status": "failed"})

    logger.info(
        "[Extraction] Dispatching to %s for '%s'.", tool_name, state.pdf_path
    )

    try:
        markdown_path, markdown_content = tool_fn(
            pdf_path=state.pdf_path,
            output_dir=_OUTPUT_DIR,
        )
        logger.info(
            "[Extraction] %s completed. Markdown: %d chars → %s",
            tool_name,
            len(markdown_content),
            markdown_path,
        )
        return state.model_copy(
            update={
                "markdown_path": markdown_path,
                "markdown_content": markdown_content,
                "status": "extracted",
            }
        )

    except (OCRExtractionError, MarkItDownExtractionError, TableExtractionError) as exc:
        logger.error("[Extraction] %s failed: %s", tool_name, exc)
        return state.model_copy(update={"error": str(exc), "status": "failed"})

    except FileNotFoundError as exc:
        logger.error("[Extraction] PDF not found: %s", exc)
        return state.model_copy(update={"error": str(exc), "status": "failed"})

    except Exception as exc:
        logger.exception("[Extraction] Unexpected error from %s: %s", tool_name, exc)
        return state.model_copy(update={"error": str(exc), "status": "failed"})
