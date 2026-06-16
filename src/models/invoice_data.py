# src/models/invoice_data.py
# ─────────────────────────────────────────────────────────────────────────────
# Output data model for the Summarization Agent.
#
# Design: fixed outer envelope (metadata) + fully dynamic inner fields dict.
# The LLM decides what fields exist — we never drop unknown invoice fields.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class ExtractionMetadata(BaseModel):
    """
    Stable envelope always present in every result, regardless of document type.
    Provides programmatic reliability while `fields` remains fully dynamic.
    """

    document_type: str = Field(
        ...,
        description="Detected document category, e.g. invoice, credit_note, purchase_order.",
    )
    extraction_confidence: Literal["high", "medium", "low"] = Field(
        ...,
        description="LLM self-assessed confidence in the completeness of extraction.",
    )
    notes: Optional[str] = Field(
        None,
        description="Any caveats, ambiguities, or observations from the LLM during extraction.",
    )


class DynamicInvoiceResult(BaseModel):
    """
    Top-level result returned by the Summarization Agent.

    `fields` is intentionally typed as dict[str, Any] — its structure is
    discovered dynamically by the LLM based on what is actually present in
    the document. This prevents silent field drops that would occur with a
    hardcoded schema.

    Typical (non-exhaustive) shape of `fields`:
    {
      "seller_info":    { "name": ..., "GSTIN": ..., "address": ... },
      "buyer_info":     { "name": ..., "PO_number": ... },
      "document_info":  { "invoice_number": ..., "date": ..., "due_date": ... },
      "line_items":     [ { "description": ..., "qty": ..., "rate": ..., "amount": ... } ],
      "tax_breakdown":  { "CGST": ..., "SGST": ..., "IGST": ... },
      "totals":         { "subtotal": ..., "grand_total": ..., "currency": ... },
      "payment_info":   { "bank": ..., "account": ..., "terms": ... },
      "additional_info": { ... }
    }

    Field names within each section mirror the actual labels in the source document
    (e.g. "GSTIN" is preserved as "GSTIN", not normalised to "tax_id").
    """

    metadata: ExtractionMetadata
    fields: dict[str, Any] = Field(
        default_factory=dict,
        description="Dynamically discovered invoice data, grouped into sections by the LLM.",
    )
