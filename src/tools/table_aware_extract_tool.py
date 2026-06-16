# src/tools/table_aware_extract_tool.py
# ─────────────────────────────────────────────────────────────────────────────
# Tool C — Table-aware extractor for PDFs with structured tabular data.
#
# Strategy (per page):
#   1. Use pdfplumber to detect and extract tables → serialise as GFM Markdown.
#   2. Use pdfplumber's text extraction for non-table text blocks.
#   3. Merge text + table sections in page order to preserve document flow.
#
# This ensures table column structure is preserved while surrounding context
# (vendor name, totals paragraph, notes, etc.) remains readable.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import pdfplumber

from src.constants import (
    TABLE_STRATEGY_CASCADE,
    TABLE_MIN_COLUMNS,
    TABLE_BBOX_TOLERANCE,
    MARKDOWN_OUTPUT_DIR,
)
from src.utils.markdown_utils import clean_markdown, table_to_markdown, write_markdown, clean_uuid_prefix

logger = logging.getLogger(__name__)


class TableExtractionError(Exception):
    """Raised when no usable content could be extracted."""


# Strategy cascade is defined in src.constants.TABLE_STRATEGY_CASCADE.
# Imported above as TABLE_STRATEGY_CASCADE.
_STRATEGY_CASCADE = TABLE_STRATEGY_CASCADE


def _detect_tables_with_fallback(
    page: pdfplumber.page.Page,
) -> tuple[list, list, str]:
    """
    Try each strategy in _STRATEGY_CASCADE until tables are found.

    Returns the first strategy that produces at least one non-trivial table
    (more than 1 column). Falls back gracefully through the cascade.

    Args:
        page: A pdfplumber Page object.

    Returns:
        Tuple of (tables, table_bboxes, strategy_name_used).
        tables and table_bboxes are empty lists if no strategy finds tables.
    """
    for strategy in _STRATEGY_CASCADE:
        strategy_name = strategy["name"]
        settings = {k: v for k, v in strategy.items() if k != "name"}
        try:
            tables = page.extract_tables(settings)
            if not tables:
                continue

            # Filter out degenerate single-column tables (usually plain text)
            real_tables = [t for t in tables if t and len(t[0]) > TABLE_MIN_COLUMNS]
            if not real_tables:
                continue

            # Get bounding boxes of the real tables
            table_objs = page.find_tables(settings)
            bboxes = [obj.bbox for obj in table_objs]

            logger.debug(
                "[Tool C] Page %d: found %d table(s) via '%s' strategy.",
                page.page_number,
                len(real_tables),
                strategy_name,
            )
            return real_tables, bboxes, strategy_name

        except Exception as exc:
            logger.debug(
                "[Tool C] Strategy '%s' failed on page %d: %s",
                strategy_name, page.page_number, exc,
            )
            continue

    return [], [], "none"


def _extract_page_content(page: pdfplumber.page.Page) -> str:
    """
    Extract a single page's content as Markdown, interleaving text and tables
    in document order.

    Uses a three-strategy cascade for table detection:
      1. lines   — explicit bordered tables (most precise)
      2. lines+text — horizontal lines with text-aligned columns
      3. text    — borderless whitespace-aligned tables

    Args:
        page: A pdfplumber Page object.

    Returns:
        Markdown string for the page, or empty string if nothing found.
    """
    sections: list[str] = []

    try:
        tables, table_bboxes, strategy_used = _detect_tables_with_fallback(page)

        if tables:
            # Extract text outside all detected table bounding boxes
            non_table_text = ""
            try:
                if table_bboxes:
                    all_words = page.extract_words()
                    outside_words = [
                        w for w in all_words
                        if not any(_word_in_bbox(w, bbox) for bbox in table_bboxes)
                    ]
                    non_table_text = " ".join(w["text"] for w in outside_words).strip()
                else:
                    non_table_text = (page.extract_text() or "").strip()
            except Exception as exc:
                logger.debug(
                    "Non-table text extraction failed on page %d: %s",
                    page.page_number, exc,
                )
                non_table_text = (page.extract_text() or "").strip()

            if non_table_text:
                sections.append(non_table_text)

            for table in tables:
                md_table = table_to_markdown(table)
                if md_table:
                    sections.append(md_table)

        else:
            # No tables found by any strategy — fall back to plain text
            logger.debug(
                "[Tool C] Page %d: no tables detected; using plain text.",
                page.page_number,
            )
            text = (page.extract_text() or "").strip()
            if text:
                sections.append(text)

    except Exception as exc:
        logger.warning("Failed to process page %d: %s", page.page_number, exc)

    return "\n\n".join(sections)


def _word_in_bbox(
    word: dict,
    bbox: tuple[float, float, float, float],
) -> bool:
    """
    Return True if the word's bounding box overlaps with the given bbox.

    Args:
        word: Word dict from pdfplumber `extract_words()`.
        bbox: (x0, top, x1, bottom) bounding box.

    Returns:
        True if the word is inside the bbox.
    """
    x0, top, x1, bottom = bbox
    return (
        word["x0"] >= x0 - TABLE_BBOX_TOLERANCE
        and word["x1"] <= x1 + TABLE_BBOX_TOLERANCE
        and word["top"] >= top - TABLE_BBOX_TOLERANCE
        and word["bottom"] <= bottom + TABLE_BBOX_TOLERANCE
    )


def table_aware_extract_tool(
    pdf_path: str,
    output_dir: str = MARKDOWN_OUTPUT_DIR,
) -> tuple[str, str]:
    """
    Extract text + tables from a native PDF and write a structured .md file.

    Each page is rendered as a Markdown section. Tables within a page are
    serialised as GFM tables immediately after surrounding context text.

    Args:
        pdf_path: Path to the PDF with tables.
        output_dir: Directory where the .md output file will be written.

    Returns:
        Tuple of (markdown_path, markdown_content).

    Raises:
        FileNotFoundError: If the PDF does not exist.
        TableExtractionError: If no content could be extracted from any page.
    """
    pdf_path_obj = Path(pdf_path)
    if not pdf_path_obj.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    invoice_name = pdf_path_obj.stem
    output_path = str(Path(output_dir) / f"{invoice_name}_table.md")

    logger.info("[Tool C] Starting table-aware extraction: %s", pdf_path)

    page_sections: list[str] = []

    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                page_content = _extract_page_content(page)
                if page_content.strip():
                    page_sections.append(
                        f"## Page {page.page_number}\n\n{page_content}"
                    )
                    logger.debug(
                        "[Tool C] Page %d: %d chars extracted.",
                        page.page_number,
                        len(page_content),
                    )
                else:
                    logger.warning(
                        "[Tool C] Page %d: no content extracted.", page.page_number
                    )
    except Exception as exc:
        raise TableExtractionError(
            f"pdfplumber failed to open '{pdf_path}': {exc}"
        ) from exc

    if not page_sections:
        raise TableExtractionError(
            f"Table-aware extraction produced no content from '{pdf_path}'."
        )

    clean_title = clean_uuid_prefix(invoice_name)
    header = f"# {clean_title} (Table-Aware Extraction)\n\n"
    markdown_content = clean_markdown(
        header + "\n\n---\n\n".join(page_sections)
    )

    write_markdown(markdown_content, output_path)
    logger.info("[Tool C] Done. Output: %s", output_path)

    return output_path, markdown_content
