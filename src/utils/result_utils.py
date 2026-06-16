# src/utils/result_utils.py
# ─────────────────────────────────────────────────────────────────────────────
# Safe accessor helpers for DynamicInvoiceResult.
#
# Because `fields` is dict[str, Any], callers need robust helpers to avoid
# KeyError / TypeError when sections or keys are absent.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from src.models.invoice_data import DynamicInvoiceResult

logger = logging.getLogger(__name__)


def get_section(result: DynamicInvoiceResult, section: str) -> Any:
    """
    Return the value of a top-level section from `result.fields`.

    Args:
        result: The DynamicInvoiceResult to query.
        section: Section name (e.g. "seller_info", "totals").

    Returns:
        The section value (dict or list), or None if absent.
    """
    return result.fields.get(section)


def get_field(result: DynamicInvoiceResult, section: str, key: str) -> Any:
    """
    Safe two-level accessor into result.fields[section][key].

    Args:
        result: The DynamicInvoiceResult to query.
        section: Top-level section name.
        key: Field key within the section.

    Returns:
        The field value, or None if section or key is absent.
    """
    section_data = result.fields.get(section)
    if isinstance(section_data, dict):
        return section_data.get(key)
    return None


def get_line_items(result: DynamicInvoiceResult) -> list[dict[str, Any]]:
    """
    Return the line_items list from result.fields.

    Looks for common section names: "line_items", "items", "line items".

    Returns:
        List of line-item dicts. Empty list if absent or malformed.
    """
    candidates = ["line_items", "items", "line items", "Line Items", "Line_Items"]
    for name in candidates:
        value = result.fields.get(name)
        if isinstance(value, list):
            return value
    return []


def flatten_to_csv_row(result: DynamicInvoiceResult) -> dict[str, str]:
    """
    Flatten all scalar (non-list, non-dict) leaf values into a single flat dict.

    Useful for writing a summary CSV where each row = one invoice.
    Nested dicts are dot-notated (e.g. "seller_info.name").
    Lists are serialised as JSON strings.

    Args:
        result: The DynamicInvoiceResult to flatten.

    Returns:
        Flat dict of str → str suitable for csv.DictWriter.
    """
    flat: dict[str, str] = {
        "document_type": result.metadata.document_type,
        "extraction_confidence": result.metadata.extraction_confidence,
        "notes": result.metadata.notes or "",
    }

    def _recurse(obj: Any, prefix: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                _recurse(v, f"{prefix}.{k}" if prefix else k)
        elif isinstance(obj, list):
            flat[prefix] = json.dumps(obj, ensure_ascii=False)
        else:
            flat[prefix] = str(obj) if obj is not None else ""

    _recurse(result.fields, "")
    return flat


def write_result_json(result: DynamicInvoiceResult, output_path: str) -> None:
    """
    Serialise a DynamicInvoiceResult to a pretty-printed JSON file.

    Args:
        result: The result to write.
        output_path: Destination .json file path.
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = result.model_dump()
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Result JSON written → %s", output_path)
