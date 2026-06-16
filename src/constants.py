# src/constants.py
# ─────────────────────────────────────────────────────────────────────────────
# Central constants for the Invoice PDF Analysis multi-agent system.
#
# All magic numbers, tunable thresholds, model names, directory paths, and
# string literals that were previously scattered across the codebase are
# consolidated here so they can be changed in a single place.
# ─────────────────────────────────────────────────────────────────────────────

import os

# ── LLM / API ─────────────────────────────────────────────────────────────────

# Default Gemini model used by all agents (override via GEMINI_MODEL env var)
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

# Classifier agent: low token cap — only needs a single label
CLASSIFIER_MAX_OUTPUT_TOKENS: int = 16
CLASSIFIER_TEMPERATURE: float = 0.0

# Summarization agent: raised high to prevent mid-JSON truncation on large docs
SUMMARIZATION_MAX_OUTPUT_TOKENS: int = 65_536
SUMMARIZATION_TEMPERATURE: float = 0.0

# Chat endpoint (app.py): conversational answers, no need for huge outputs
CHAT_MAX_OUTPUT_TOKENS: int = 2_048
CHAT_TEMPERATURE: float = 0.0

# ── Retry / back-off (summarization agent) ────────────────────────────────────

# Delays (seconds) between consecutive retry attempts: [before attempt 2, before attempt 3, ...]
RETRY_DELAYS: list[int] = [10, 30, 60]

# ── Classifier thresholds ─────────────────────────────────────────────────────

# Characters of selectable text below this → document treated as scanned (image-based)
SCANNED_TEXT_THRESHOLD: int = 50

# Characters between SCANNED_TEXT_THRESHOLD and this → ambiguous; fall back to LLM
AMBIGUOUS_TEXT_THRESHOLD: int = 150

# Number of characters sampled from the PDF for classification probing
PROBE_TEXT_MAX_CHARS: int = 500

# ── PDF probing limits ────────────────────────────────────────────────────────

# Maximum pages inspected by probe_text()
PROBE_MAX_PAGES: int = 2

# Maximum pages inspected by has_tables()
HAS_TABLES_MAX_PAGES: int = 5

# ── Output directories (overridable via environment variables) ─────────────────

MARKDOWN_OUTPUT_DIR: str = os.getenv("MARKDOWN_OUTPUT_DIR", "output/markdown")
RESULTS_OUTPUT_DIR: str  = os.getenv("RESULTS_OUTPUT_DIR",  "output/results")

# ── App (FastAPI) directories ─────────────────────────────────────────────────

UPLOADS_DIR: str  = "output/uploads"
STATIC_DIR: str   = "src/templates"
REPORTS_DIR: str  = "output/reports"

# ── Markdown / table cleaning ─────────────────────────────────────────────────

# Minimum fraction of cells in a column that must be non-empty to keep the column.
# Columns below this are considered phantom spacing artefacts from pdfplumber.
MIN_COLUMN_FILL_RATIO: float = 0.30

# Cells/lines longer than this with no whitespace are treated as barcode blobs.
BARCODE_MIN_LEN: int = 20

# Grounding verifier: minimum token match ratio required to accept a text value
GROUNDING_TOKEN_MATCH_RATIO: float = 0.75

# Grounding verifier: values longer than this use a partial-match strategy (first 60%)
GROUNDING_LONG_VALUE_MIN_LEN: int = 40

# Grounding verifier: values with fewer than this many chars are skipped (too ambiguous)
GROUNDING_MIN_VALUE_LEN: int = 2

# ── OCR (Tool A) ──────────────────────────────────────────────────────────────

# Tesseract configuration flags
TESSERACT_CONFIG: str = "--oem 3 --psm 6"

# DPI for the quick first-page language-probe conversion
OCR_PROBE_DPI: int = 72

# DPI for the full OCR page conversion
OCR_FULL_DPI: int = 300

# Minimum character hits in a text sample to consider a script "detected"
OCR_SCRIPT_DETECTION_MIN_HITS: int = 5

# Tesseract language code fallback
OCR_DEFAULT_LANG: str = "eng"

# ── Table-aware extractor (Tool C) ────────────────────────────────────────────

# Word-overlap tolerance (points) used in the bbox intersection check
TABLE_BBOX_TOLERANCE: float = 2.0

# Minimum number of columns for a table to be considered "real" (not plain text)
TABLE_MIN_COLUMNS: int = 2  # i.e., > 1

# pdfplumber table-detection strategy cascade
# Each entry is tried in order; the first one that finds real tables wins.
TABLE_STRATEGY_CASCADE: list[dict] = [
    {
        # Strategy 1: Bordered tables — explicit vertical + horizontal lines
        "name": "lines",
        "vertical_strategy": "lines",
        "horizontal_strategy": "lines",
        "snap_tolerance": 3,
        "join_tolerance": 3,
        "edge_min_length": 3,
        "min_words_vertical": 1,
        "min_words_horizontal": 1,
    },
    {
        # Strategy 2: Mixed — horizontal lines + text-aligned columns
        "name": "lines+text",
        "vertical_strategy": "text",
        "horizontal_strategy": "lines",
        "snap_tolerance": 3,
        "join_tolerance": 3,
        "edge_min_length": 3,
        "min_words_vertical": 3,
        "min_words_horizontal": 1,
    },
    {
        # Strategy 3: Borderless — pure text/whitespace alignment (no grid lines)
        "name": "text",
        "vertical_strategy": "text",
        "horizontal_strategy": "text",
        "snap_tolerance": 3,
        "join_tolerance": 3,
        "min_words_vertical": 3,
        "min_words_horizontal": 3,
    },
]

# ── Security scanner ──────────────────────────────────────────────────────────

# Severity level labels
SEV_CRITICAL: str = "critical"
SEV_HIGH:     str = "high"
SEV_MEDIUM:   str = "medium"
SEV_LOW:      str = "low"
SEV_INFO:     str = "info"

# Maximum URL length considered safe; longer URLs are flagged as suspicious
MAX_SAFE_URL_LEN: int = 200

# PDF producers whose presence is flagged as informational (verify authenticity)
SUSPICIOUS_PDF_PRODUCERS: list[str] = ["ghostscript", "foxit", "nitro", "prince"]

# Batch pipeline cooldown (seconds) between consecutive files to avoid API 503s
BATCH_COOLDOWN_SECONDS: int = 5

# ── Logging format ────────────────────────────────────────────────────────────

LOG_FORMAT: str = "%(asctime)s  %(levelname)-8s  %(name)s — %(message)s"
LOG_DATEFMT: str = "%H:%M:%S"

# Third-party loggers to silence in non-verbose mode
NOISY_LOGGERS: list[str] = ["httpx", "httpcore", "urllib3", "pdfminer"]
