# src/workflows/invoice_pipeline.py
# ─────────────────────────────────────────────────────────────────────────────
# LangGraph pipeline — wires Security → Classifier → Extraction → Summarization.
#
# Graph structure:
#   START → security ──(blocked)──────────────────────────────────→ END
#                    ──(safe / suspicious)──→ classifier → extraction
#                                                       ──(failed)─→ END
#                                                       ──(ok)─────→ summarization → END
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from langgraph.graph import StateGraph, START, END

from src.models.state import InvoiceState
from src.agents.security_agent import security_node
from src.agents.classifier_agent import classifier_node
from src.agents.extraction_agent import extraction_node
from src.agents.summarization_agent import summarization_node

logger = logging.getLogger(__name__)


# ── Node wrappers (dict ↔ InvoiceState) ──────────────────────────────────────
def _security(state: dict[str, Any]) -> dict[str, Any]:
    return security_node(InvoiceState(**state)).model_dump()

def _classifier(state: dict[str, Any]) -> dict[str, Any]:
    return classifier_node(InvoiceState(**state)).model_dump()

def _extraction(state: dict[str, Any]) -> dict[str, Any]:
    return extraction_node(InvoiceState(**state)).model_dump()

def _summarization(state: dict[str, Any]) -> dict[str, Any]:
    return summarization_node(InvoiceState(**state)).model_dump()


# ── Conditional edges ─────────────────────────────────────────────────────────
def _after_security(state: dict[str, Any]) -> str:
    """Halt immediately if the security agent blocked the document."""
    if state.get("status") == "blocked":
        logger.warning(
            "[Pipeline] Document BLOCKED by security agent: %s",
            state.get("security_summary", ""),
        )
        return END
    return "classifier"


def _after_extraction(state: dict[str, Any]) -> str:
    """Skip summarization if extraction failed."""
    if state.get("status") == "failed":
        logger.warning("[Pipeline] Extraction failed; skipping summarization.")
        return END
    return "summarization"


# ── Build the graph ───────────────────────────────────────────────────────────
def build_pipeline() -> Any:
    """
    Construct and compile the LangGraph invoice processing pipeline.

    Returns:
        A compiled LangGraph runnable.
    """
    graph = StateGraph(dict)

    graph.add_node("security",      _security)
    graph.add_node("classifier",    _classifier)
    graph.add_node("extraction",    _extraction)
    graph.add_node("summarization", _summarization)

    graph.add_edge(START, "security")
    graph.add_conditional_edges("security",   _after_security)
    graph.add_edge("classifier", "extraction")
    graph.add_conditional_edges("extraction", _after_extraction)
    graph.add_edge("summarization", END)

    compiled = graph.compile()
    logger.debug("Invoice pipeline compiled successfully.")
    return compiled


# ── Convenience runner ────────────────────────────────────────────────────────
def run_pipeline(pdf_path: str, schema_prompt: Optional[str] = None) -> InvoiceState:
    """
    Run the full invoice analysis pipeline on a single PDF.

    Args:
        pdf_path: Absolute or relative path to the PDF file.
        schema_prompt: Optional user-specified columns extraction prompt.

    Returns:
        Final InvoiceState with all fields populated.
    """
    pdf_path_obj = Path(pdf_path).resolve()
    invoice_name = pdf_path_obj.stem

    initial_state = InvoiceState(
        pdf_path=str(pdf_path_obj),
        invoice_name=invoice_name,
        schema_prompt=schema_prompt,
    )

    logger.info("═══ Starting pipeline for: %s ═══", invoice_name)

    pipeline  = build_pipeline()
    final_dict = pipeline.invoke(initial_state.model_dump())
    final_state = InvoiceState(**final_dict)

    logger.info(
        "═══ Pipeline complete: %s | status=%s | security=%s ═══",
        invoice_name,
        final_state.status,
        final_state.security_verdict or "not_scanned",
    )
    return final_state

