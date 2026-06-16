# src/utils/markdown_utils.py
# ─────────────────────────────────────────────────────────────────────────────
# Utilities for cleaning and serialising Markdown produced by extraction tools.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import re
import logging
from pathlib import Path

from src.constants import MIN_COLUMN_FILL_RATIO, BARCODE_MIN_LEN

logger = logging.getLogger(__name__)

# Constants are imported from src.constants (MIN_COLUMN_FILL_RATIO, BARCODE_MIN_LEN)


# ── Internal helpers ──────────────────────────────────────────────────────────

def _is_barcode_cell(text: str) -> bool:
    """Return True if a cell looks like a barcode/QR blob (long, no spaces)."""
    stripped = text.strip()
    return (
        len(stripped) > BARCODE_MIN_LEN
        and " " not in stripped
        and "\n" not in stripped
    )


def _compact_table(rows: list[list[str]]) -> list[list[str]]:
    """
    Preprocess a 2-D table (all cells already str) before Markdown serialisation.

    Pipeline:
      1. Collapse multi-line cell values into single lines (join with space).
      2. Pad all rows to equal column count.
      3. Remove columns where fewer than MIN_COLUMN_FILL_RATIO cells are non-empty
         (these are phantom spacing columns created by pdfplumber on complex PDFs).
      4. Remove rows where every cell is empty.
      5. Remove rows that are entirely barcode/gibberish text.

    Args:
        rows: 2-D list of string cell values (None already replaced with "").

    Returns:
        Cleaned 2-D list ready for Markdown serialisation.
    """
    if not rows:
        return rows

    # Step 1 — collapse multi-line cell content
    rows = [[" ".join(cell.split()) for cell in row] for row in rows]

    if not rows:
        return rows

    col_count = max(len(row) for row in rows)

    # Step 2 — pad to uniform width
    rows = [row + [""] * (col_count - len(row)) for row in rows]

    # Step 3 — prune phantom empty columns
    keep_cols: list[int] = []
    for col_idx in range(col_count):
        non_empty = sum(1 for row in rows if row[col_idx].strip())
        fill_ratio = non_empty / len(rows) if rows else 0
        if fill_ratio >= MIN_COLUMN_FILL_RATIO:
            keep_cols.append(col_idx)

    if keep_cols:
        rows = [[row[i] for i in keep_cols] for row in rows]

    # Step 4 — remove fully empty rows
    rows = [row for row in rows if any(cell.strip() for cell in row)]

    # Step 5 — remove barcode/gibberish rows
    def _row_is_barcode(row: list[str]) -> bool:
        non_empty = [c for c in row if c.strip()]
        return bool(non_empty) and all(_is_barcode_cell(c) for c in non_empty)

    rows = [row for row in rows if not _row_is_barcode(row)]

    return rows


# ── Public API ────────────────────────────────────────────────────────────────

def clean_markdown(text: str) -> str:
    """
    Normalise raw text or Markdown by:
      - Collapsing runs of 3+ blank lines into 2.
      - Stripping trailing whitespace from every line.
      - Removing common PDF extraction artefacts (form feeds, null bytes).
      - Stripping base64-encoded data-URI blobs (embedded images from markitdown).
      - Removing standalone barcode/QR text lines (long, no spaces, all caps/nums).

    Args:
        text: Raw string from an extraction tool.

    Returns:
        Cleaned Markdown string.
    """
    if not text:
        return ""

    # Remove null bytes and form feeds
    text = text.replace("\x00", "").replace("\x0c", "\n")

    # Strip base64 image data URIs (markitdown sometimes embeds these)
    text = re.sub(r"!\[.*?\]\(data:image/[^)]+\)", "[image]", text)

    lines_raw = text.splitlines()
    cleaned_lines: list[str] = []
    for line in lines_raw:
        stripped = line.strip()
        # Drop barcode/QR blob lines (long, no spaces, uppercase alphanumeric only)
        if (
            len(stripped) > BARCODE_MIN_LEN
            and " " not in stripped
            and re.fullmatch(r"[A-Z0-9\-]+", stripped)
        ):
            logger.debug("Stripped barcode line (%d chars).", len(stripped))
            continue
        cleaned_lines.append(line.rstrip())

    # Collapse 3+ consecutive blank lines → 2 blank lines
    cleaned: list[str] = []
    blank_count = 0
    for line in cleaned_lines:
        if line == "":
            blank_count += 1
            if blank_count <= 2:
                cleaned.append(line)
        else:
            blank_count = 0
            cleaned.append(line)

    return "\n".join(cleaned).strip()


def table_to_markdown(table: list[list[str | None]]) -> str:
    """
    Convert a pdfplumber table into a compact GFM Markdown table.

    Applies a full preprocessing pipeline before serialisation:
      - Normalise None → "" and escape pipe characters
      - Collapse multi-line cell content to single lines
      - Prune phantom empty columns (fill ratio < 30%)
      - Drop empty rows and barcode rows

    Args:
        table: 2-D list of cell values from pdfplumber's `extract_tables()`.

    Returns:
        A compact GFM Markdown table string, or empty string if nothing remains.
    """
    if not table:
        return ""

    # Normalise: replace None → "", cast to str, escape pipes
    rows: list[list[str]] = [
        [
            str(cell).replace("|", "\\|").strip() if cell is not None else ""
            for cell in row
        ]
        for row in table
    ]

    # Apply compaction pipeline
    rows = _compact_table(rows)

    if not rows:
        return ""

    col_count = len(rows[0])
    if col_count == 0:
        return ""

    header = rows[0]
    data_rows = rows[1:]

    md_lines: list[str] = []
    md_lines.append("| " + " | ".join(header) + " |")
    md_lines.append("| " + " | ".join(["---"] * col_count) + " |")
    for row in data_rows:
        padded = row + [""] * (col_count - len(row))
        md_lines.append("| " + " | ".join(padded) + " |")

    return "\n".join(md_lines)


def write_markdown(content: str, output_path: str) -> None:
    """
    Write Markdown content to a file, creating parent directories as needed.

    Args:
        content: Cleaned Markdown string.
        output_path: Destination file path (e.g. output/markdown/invoice.md).
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    logger.info("Markdown written → %s (%d chars)", output_path, len(content))


def clean_uuid_prefix(name: str) -> str:
    """
    Strip a 36-character UUID prefix and separating underscore if present at the start.
    For example: '2a30ac05-4e32-4273-aef8-0a1ebac5cece_filename' -> 'filename'.
    """
    if not name:
        return ""
    pattern = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}_"
    return re.sub(pattern, "", name)

