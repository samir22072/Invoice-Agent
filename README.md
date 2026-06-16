# 🧾 BuildEvent — Invoice PDF Analysis System

A **multi-agent LLM pipeline** built with [LangGraph](https://github.com/langchain-ai/langgraph) and Google Gemini that automatically processes invoice PDFs — extracting structured data, classifying document types, and performing security scans — all in a single CLI command.

---

## ✨ Features

- 🔍 **PDF Security Scanning** — Detects malicious embeddings, suspicious URLs, metadata anomalies, and dangerous payloads before processing
- 📄 **Multi-strategy Text Extraction** — Uses `markitdown`, `pdfplumber` (table-aware), and Tesseract OCR as fallback tools
- 🤖 **Multi-Agent Orchestration** — Separate LLM agents for classification, extraction, summarization, and security analysis
- 📊 **Structured Data Extraction** — Outputs clean, validated JSON with vendor info, line items, totals, and more
- ⚡ **Batch Mode** — Process entire directories of PDFs with rate-limit-aware cooldowns
- 🌐 **Web UI** — Optional Flask-based web interface for drag-and-drop invoice uploads (`app.py`)

---

## 🗂️ Project Structure

```
BuildEvent/
├── main.py                  # CLI entry point
├── app.py                   # Flask web UI
├── requirements.txt         # Python dependencies
├── .env                     # Environment variables (not committed)
├── .env.example             # Example environment file
├── invoices/                # Input PDF files
├── output/                  # Extracted markdown & JSON results
└── src/
    ├── agents/
    │   ├── classifier_agent.py      # Classifies document type
    │   ├── extraction_agent.py      # Extracts structured fields
    │   ├── summarization_agent.py   # Summarizes & finalizes output
    │   ├── security_agent.py        # Orchestrates security checks
    │   └── prompts.py               # Shared LLM prompts
    ├── tools/
    │   ├── pdf_security_scanner.py  # PDF threat detection tool
    │   ├── markitdown_extract_tool.py
    │   ├── ocr_extract_tool.py      # Tesseract OCR fallback
    │   └── table_aware_extract_tool.py
    ├── models/                      # Pydantic data models / state
    ├── utils/                       # Shared utilities
    ├── workflows/
    │   └── invoice_pipeline.py      # LangGraph pipeline definition
    └── templates/
        └── index.html               # Web UI template
```

---

## 🚀 Getting Started

### 1. Prerequisites

- Python 3.11+
- [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) (for OCR fallback)

```bash
# macOS
brew install tesseract
```

### 2. Clone & Set Up the Environment

```bash
git clone <your-repo-url>
cd BuildEvent

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

### 3. Configure Environment Variables

```bash
cp .env.example .env
# Edit .env and add your Gemini API key
```

---

## 💻 Usage

### CLI — Single File

```bash
python main.py --file invoices/invoice.pdf
```

### CLI — Batch Mode

```bash
python main.py --batch invoices/
```

### CLI — Verbose Logging

```bash
python main.py --file invoices/invoice.pdf --verbose
```

### Web UI

```bash
python app.py
# Open http://localhost:5000
```

---

## 📦 Dependencies

| Package | Purpose |
|---|---|
| `langgraph` | Multi-agent workflow orchestration |
| `langchain-google-genai` | LangChain ↔ Gemini integration |
| `google-genai` | Google Gemini LLM client |
| `pdfplumber` | Table-aware PDF text extraction |
| `markitdown` | PDF → Markdown conversion |
| `pdf2image` + `pytesseract` | OCR fallback for image-based PDFs |
| `Pillow` | Image processing |
| `pydantic` | Data validation & typed models |
| `json-repair` | Handles truncated/malformed LLM JSON output |
| `python-dotenv` | `.env` file loading |

---

## 🔒 Security

- API keys are stored in `.env` and **never committed** to version control.
- The PDF security scanner checks for embedded scripts, suspicious URLs, and dangerous metadata before any LLM processing occurs.
- Dangerous PDFs are **blocked** and not forwarded to downstream agents.

---

## 📄 License

MIT
