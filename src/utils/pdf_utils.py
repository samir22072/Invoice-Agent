# src/utils/pdf_utils.py
# ─────────────────────────────────────────────────────────────────────────────
# Shared PDF helpers used across the Classifier Agent and extraction tools.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import pdfplumber

logger = logging.getLogger(__name__)


def probe_text(pdf_path: str, max_chars: int = 500) -> str:
    """
    Extract a sample of raw text from the first two pages of a PDF.

    Returns an empty string if the PDF has no selectable text (scanned),
    or if extraction fails.

    Args:
        pdf_path: Absolute or relative path to the PDF.
        max_chars: Maximum characters to return (for LLM prompts — keeps tokens low).

    Returns:
        Extracted text sample, stripped of excess whitespace.
    """
    try:
        with pdfplumber.open(pdf_path) as pdf:
            text_parts: list[str] = []
            for page in pdf.pages[:2]:
                raw = page.extract_text() or ""
                text_parts.append(raw)
            combined = "\n".join(text_parts).strip()
            return combined[:max_chars]
    except Exception as exc:
        logger.warning("probe_text failed for '%s': %s", pdf_path, exc)
        return ""


def has_tables(pdf_path: str) -> bool:
    """
    Return True if pdfplumber detects at least one table in the PDF.

    Uses the first 5 pages to keep detection fast. A single table found
    anywhere in those pages triggers a True result.

    Args:
        pdf_path: Path to the PDF file.

    Returns:
        True if tables are detected, False otherwise.
    """
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages[:5]:
                tables = page.extract_tables()
                if tables:
                    logger.debug(
                        "Table detected on page %d of '%s'",
                        page.page_number,
                        pdf_path,
                    )
                    return True
        return False
    except Exception as exc:
        logger.warning("has_tables failed for '%s': %s", pdf_path, exc)
        return False


def pdf_page_count(pdf_path: str) -> int:
    """Return the number of pages in a PDF. Returns 0 on error."""
    try:
        with pdfplumber.open(pdf_path) as pdf:
            return len(pdf.pages)
    except Exception as exc:
        logger.warning("pdf_page_count failed for '%s': %s", pdf_path, exc)
        return 0


def validate_pdf(pdf_path: str) -> None:
    """
    Raise FileNotFoundError or ValueError if the path is invalid or not a PDF.

    Args:
        pdf_path: Path to validate.

    Raises:
        FileNotFoundError: If the file does not exist.
        ValueError: If the file extension is not .pdf.
    """
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")
    if path.suffix.lower() != ".pdf":
        raise ValueError(f"Expected a .pdf file, got: {path.suffix}")
