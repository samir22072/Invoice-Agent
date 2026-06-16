# src/tools/ocr_extract_tool.py
# ─────────────────────────────────────────────────────────────────────────────
# Tool A — OCR-based extractor for scanned PDF documents.
#
# Pipeline:
#   PDF → page images (pdf2image @ 300 DPI) → Tesseract OCR → Markdown
#
# Each page's OCR output is wrapped in a Markdown section (## Page N) to
# preserve document structure for the downstream Summarization Agent.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytesseract
from pdf2image import convert_from_path
from PIL.Image import Image

from src.utils.markdown_utils import clean_markdown, write_markdown, clean_uuid_prefix
from src.constants import (
    TESSERACT_CONFIG,
    OCR_PROBE_DPI,
    OCR_FULL_DPI,
    OCR_SCRIPT_DETECTION_MIN_HITS,
    OCR_DEFAULT_LANG,
    MARKDOWN_OUTPUT_DIR,
)

logger = logging.getLogger(__name__)

# OCR constants imported from src.constants:
#   TESSERACT_CONFIG, OCR_DEFAULT_LANG, OCR_SCRIPT_DETECTION_MIN_HITS

# Script-detection character ranges for language selection
_SCRIPT_RANGES = {
    "hin": (0x0900, 0x097F),   # Devanagari (Hindi, Marathi, Sanskrit)
    "tam": (0x0B80, 0x0BFF),   # Tamil
    "tel": (0x0C00, 0x0C7F),   # Telugu
    "kan": (0x0C80, 0x0CFF),   # Kannada
    "mal": (0x0D00, 0x0D7F),   # Malayalam
    "guj": (0x0A80, 0x0AFF),   # Gujarati
    "pan": (0x0A00, 0x0A7F),   # Punjabi (Gurmukhi)
    "ara": (0x0600, 0x06FF),   # Arabic
}


def _available_tesseract_langs() -> set[str]:
    """Return set of language codes installed in this Tesseract instance."""
    try:
        result = subprocess.run(
            ["tesseract", "--list-langs"],
            capture_output=True, text=True, timeout=5,
        )
        langs = set()
        for line in (result.stdout + result.stderr).splitlines():
            line = line.strip()
            if line and not line.startswith("List") and len(line) <= 10:
                langs.add(line)
        return langs
    except Exception:
        return {"eng"}


def _detect_ocr_language(text_sample: str) -> str:
    """
    Detect the dominant script in a text sample and return a Tesseract
    language string that covers it.

    Falls back to 'eng' if detection fails or the required language pack
    is not installed.

    Args:
        text_sample: A short string of characters from the document.

    Returns:
        Tesseract language string, e.g. 'eng', 'hin+eng', 'ara'.
    """
    if not text_sample.strip():
        return "eng"

    available = _available_tesseract_langs()
    detected: list[str] = []

    for lang, (start, end) in _SCRIPT_RANGES.items():
        count = sum(1 for ch in text_sample if start <= ord(ch) <= end)
        if count > OCR_SCRIPT_DETECTION_MIN_HITS and lang in available:
            detected.append(lang)
            logger.info("[OCR] Detected script: %s", lang)

    if not detected:
        return OCR_DEFAULT_LANG

    # Always include eng as a secondary language for mixed docs
    langs = detected + ([OCR_DEFAULT_LANG] if OCR_DEFAULT_LANG in available else [])
    return "+".join(langs)



class OCRExtractionError(Exception):
    """Raised when OCR produces no usable text from a PDF."""


def ocr_extract_tool(pdf_path: str, output_dir: str = MARKDOWN_OUTPUT_DIR) -> tuple[str, str]:
    """
    Extract text from a scanned PDF using Tesseract OCR and write a .md file.

    Args:
        pdf_path: Path to the scanned PDF.
        output_dir: Directory where the .md output file will be written.

    Returns:
        Tuple of (markdown_path, markdown_content).

    Raises:
        FileNotFoundError: If the PDF does not exist.
        OCRExtractionError: If OCR produces no text across all pages.
    """
    pdf_path_obj = Path(pdf_path)
    if not pdf_path_obj.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    invoice_name = pdf_path_obj.stem
    output_path = str(Path(output_dir) / f"{invoice_name}_ocr.md")

    logger.info("[Tool A] Starting OCR extraction: %s", pdf_path)

    # ── Step 0: Probe first-page text for language detection ──────────────────
    ocr_lang = "eng"  # default
    try:
        # Convert just the first page at low DPI for a quick language probe
        probe_images = convert_from_path(pdf_path, dpi=OCR_PROBE_DPI, first_page=1, last_page=1)
        if probe_images:
            probe_text = pytesseract.image_to_string(
                probe_images[0], lang=OCR_DEFAULT_LANG, config=TESSERACT_CONFIG
            )
            ocr_lang = _detect_ocr_language(probe_text)
            logger.info("[Tool A] Selected OCR language: %s", ocr_lang)
    except Exception as exc:
        logger.debug("[Tool A] Language probe failed (%s); defaulting to 'eng'.", exc)

    # ── Step 1: Convert PDF pages to images ───────────────────────────────────
    try:
        images: list[Image] = convert_from_path(pdf_path, dpi=OCR_FULL_DPI)
    except Exception as exc:
        raise OCRExtractionError(f"pdf2image failed for '{pdf_path}': {exc}") from exc

    logger.info("[Tool A] Converted %d page(s) to images.", len(images))

    # ── Step 2: Run Tesseract OCR on each page ────────────────────────────────
    page_sections: list[str] = []
    for idx, image in enumerate(images, start=1):
        try:
            raw_text: str = pytesseract.image_to_string(
                image,
                lang=ocr_lang,
                config=TESSERACT_CONFIG,
            )
            cleaned = clean_markdown(raw_text)
            if cleaned:
                page_sections.append(f"## Page {idx}\n\n{cleaned}")
                logger.debug("[Tool A] Page %d: extracted %d chars.", idx, len(cleaned))
            else:
                logger.warning("[Tool A] Page %d: OCR returned empty text.", idx)
        except Exception as exc:
            logger.warning("[Tool A] Page %d OCR failed: %s", idx, exc)

    # ── Step 3: Validate that we got something ────────────────────────────────
    if not page_sections:
        raise OCRExtractionError(
            f"OCR produced no text from any page of '{pdf_path}'. "
            "The document may be corrupted or the DPI too low."
        )

    # ── Step 4: Assemble final Markdown ───────────────────────────────────────
    clean_title = clean_uuid_prefix(invoice_name)
    header = f"# {clean_title} (OCR Extraction)\n\n"
    markdown_content = header + "\n\n---\n\n".join(page_sections)

    # ── Step 5: Write to disk ─────────────────────────────────────────────────
    write_markdown(markdown_content, output_path)
    logger.info("[Tool A] Done. Output: %s", output_path)

    return output_path, markdown_content
