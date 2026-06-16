# src/tools/markitdown_extract_tool.py
# ─────────────────────────────────────────────────────────────────────────────
# Tool B — markitdown-based extractor for clean digital text PDFs.
#
# Uses Microsoft's markitdown library for high-quality PDF→Markdown conversion.
# Falls back to pdfplumber plain-text extraction if markitdown fails.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
from pathlib import Path

import pdfplumber
from markitdown import MarkItDown

from src.utils.markdown_utils import clean_markdown, write_markdown, clean_uuid_prefix
from src.constants import MARKDOWN_OUTPUT_DIR

logger = logging.getLogger(__name__)


class MarkItDownExtractionError(Exception):
    """Raised when both markitdown and the pdfplumber fallback produce no text."""


def markitdown_extract_tool(
    pdf_path: str,
    output_dir: str = MARKDOWN_OUTPUT_DIR,
) -> tuple[str, str]:
    """
    Convert a plain-text PDF to Markdown using markitdown, with a
    pdfplumber fallback if markitdown fails or returns empty content.

    Args:
        pdf_path: Path to the native-text PDF.
        output_dir: Directory where the .md output file will be written.

    Returns:
        Tuple of (markdown_path, markdown_content).

    Raises:
        FileNotFoundError: If the PDF does not exist.
        MarkItDownExtractionError: If both extraction strategies fail.
    """
    pdf_path_obj = Path(pdf_path)
    if not pdf_path_obj.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    invoice_name = pdf_path_obj.stem
    output_path = str(Path(output_dir) / f"{invoice_name}_text.md")

    logger.info("[Tool B] Starting markitdown extraction: %s", pdf_path)

    markdown_content: str = ""

    # ── Primary: markitdown ───────────────────────────────────────────────────
    try:
        md = MarkItDown()
        result = md.convert(pdf_path)
        raw = result.text_content or ""
        markdown_content = clean_markdown(raw)
        if markdown_content:
            logger.info(
                "[Tool B] markitdown extracted %d chars.", len(markdown_content)
            )
        else:
            logger.warning("[Tool B] markitdown returned empty content; trying fallback.")
    except Exception as exc:
        logger.warning("[Tool B] markitdown failed (%s); trying pdfplumber fallback.", exc)

    # ── Fallback: pdfplumber plain text ───────────────────────────────────────
    if not markdown_content:
        try:
            logger.info("[Tool B] Fallback: extracting with pdfplumber.")
            parts: list[str] = []
            with pdfplumber.open(pdf_path) as pdf:
                for page in pdf.pages:
                    text = page.extract_text() or ""
                    if text.strip():
                        parts.append(f"## Page {page.page_number}\n\n{text.strip()}")
            if parts:
                clean_title = clean_uuid_prefix(invoice_name)
                markdown_content = clean_markdown(
                    f"# {clean_title} (Text Extraction)\n\n"
                    + "\n\n---\n\n".join(parts)
                )
                logger.info(
                    "[Tool B] pdfplumber fallback extracted %d chars.",
                    len(markdown_content),
                )
        except Exception as exc:
            logger.error("[Tool B] pdfplumber fallback also failed: %s", exc)

    # ── Validate ──────────────────────────────────────────────────────────────
    if not markdown_content:
        raise MarkItDownExtractionError(
            f"Both markitdown and pdfplumber extracted no text from '{pdf_path}'."
        )

    # ── Write to disk ─────────────────────────────────────────────────────────
    write_markdown(markdown_content, output_path)
    logger.info("[Tool B] Done. Output: %s", output_path)

    return output_path, markdown_content
