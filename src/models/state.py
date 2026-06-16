# src/models/state.py
# ─────────────────────────────────────────────────────────────────────────────
# Shared LangGraph state passed between every node in the invoice pipeline.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class InvoiceState(BaseModel):
    """
    Single state object that flows through the entire LangGraph pipeline.

    Each agent/node reads the fields it needs and writes only its own outputs.
    No agent ever constructs this object from scratch — it is threaded through
    the graph and mutated via `state.model_copy(update={...})`.
    """

    # ── Input ─────────────────────────────────────────────────────────────────
    pdf_path: str = Field(..., description="Absolute path to the source PDF file.")
    invoice_name: str = Field(..., description="Stem of the PDF filename (no extension).")
    schema_prompt: Optional[str] = Field(None, description="Custom extraction fields/columns requested by the user.")

    # ── Security scan output ───────────────────────────────────────────
    security_verdict: Optional[Literal["safe", "suspicious", "dangerous"]] = Field(
        None,
        description="Outcome of the pre-processing security scan.",
    )
    security_findings: Optional[list[dict]] = Field(
        None,
        description="List of security findings: [{severity, category, detail}].",
    )
    security_summary: Optional[str] = Field(
        None,
        description="One-line human-readable security scan summary.",
    )

    # ── Classifier output ─────────────────────────────────────────────────────
    document_type: Optional[Literal[
        "scanned",
        "plain_text",
        "plain_text_with_tables",
    ]] = Field(None, description="PDF category determined by the Classifier Agent.")

    # ── Extraction output ─────────────────────────────────────────────────────
    markdown_path: Optional[str] = Field(
        None, description="Path to the written .md file produced by the Extraction Agent."
    )
    markdown_content: Optional[str] = Field(
        None, description="Full Markdown text extracted from the PDF."
    )

    # ── Summarization output ──────────────────────────────────────────────────
    extracted_data: Optional[dict[str, Any]] = Field(
        None,
        description=(
            "Dynamic JSON produced by the Summarization Agent. "
            "Structure: { metadata: ExtractionMetadata, fields: dict[str, Any] }."
        ),
    )

    # ── Pipeline metadata ─────────────────────────────────────────────────────
    error: Optional[str] = Field(None, description="Error message if the pipeline failed.")
    status: Literal[
        "pending",
        "classified",
        "extracted",
        "summarized",
        "blocked",     # halted by security agent
        "failed",
    ] = Field("pending", description="Current pipeline stage.")
