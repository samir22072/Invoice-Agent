# app.py
from __future__ import annotations
import asyncio
from collections import defaultdict
import contextvars
import datetime
import logging
import os
from pathlib import Path
import threading
import uuid
from typing import Any, AsyncGenerator, Optional
from google import genai
from google.genai import types
import csv
import io
from fastapi import FastAPI, UploadFile, File, HTTPException, Response, Form
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from src.workflows.invoice_pipeline import run_pipeline
from src.models.state import InvoiceState
from src.constants import (
    UPLOADS_DIR as UPLOADS_DIR_STR,
    STATIC_DIR as STATIC_DIR_STR,
    REPORTS_DIR as REPORTS_DIR_STR,
    GEMINI_MODEL,
    CHAT_MAX_OUTPUT_TOKENS,
    CHAT_TEMPERATURE,
    LOG_FORMAT,
    LOG_DATEFMT,
    BATCH_COOLDOWN_SECONDS,
)

app = FastAPI(title="Invoice Analysis Agent Web App")
loop = None

@app.on_event("startup")
def startup_event():
    global loop
    loop = asyncio.get_running_loop()

# Enable CORS for local development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Base directories
UPLOADS_DIR = Path(UPLOADS_DIR_STR)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR = Path(STATIC_DIR_STR)
STATIC_DIR.mkdir(parents=True, exist_ok=True)
REPORTS_DIR = Path(REPORTS_DIR_STR)
REPORTS_DIR.mkdir(parents=True, exist_ok=True)

# ContextVar to track current Job ID inside logging threads
current_job_id = contextvars.ContextVar("current_job_id", default=None)

class JobLogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        # job_id -> list of log messages (for historical retrieval)
        self.logs = defaultdict(list)
        # job_id -> list of asyncio.Queues for live streaming
        self.queues = defaultdict(list)

    def emit(self, record):
        job_id = current_job_id.get()
        if not job_id:
            return
        
        try:
            msg = self.format(record)
            # Store log
            self.logs[job_id].append(msg)
            # Push to any active streaming queues
            for queue in list(self.queues[job_id]):
                try:
                    if loop:
                        loop.call_soon_threadsafe(queue.put_nowait, msg)
                    else:
                        queue.put_nowait(msg)
                except Exception:
                    pass
        except Exception:
            self.handleError(record)

# Initialize and register the logging handler globally
log_handler = JobLogHandler()
log_handler.setFormatter(
    logging.Formatter(LOG_FORMAT, datefmt=LOG_DATEFMT)
)
# Add to the root logger to capture all logs in the system
logging.getLogger().addHandler(log_handler)
logging.getLogger().setLevel(logging.INFO)

# Job results database (in-memory)
job_db: dict[str, dict[str, Any]] = {}

def execute_pipeline_task(job_id: str, pdf_path: str, schema_prompt: Optional[str] = None):
    """Worker function executed in a background thread to run the LangGraph pipeline."""
    # Set thread context
    current_job_id.set(job_id)
    
    # Log starting message
    logger = logging.getLogger("app.backend")
    logger.info("Initializing analysis agent pipeline for job: %s", job_id)
    
    try:
        final_state: InvoiceState = run_pipeline(pdf_path, schema_prompt=schema_prompt)
        
        job_db[job_id].update({
            "status": final_state.status, # e.g. "summarized", "failed", "blocked"
            "state": final_state.model_dump(),
            "error": final_state.error,
        })
        logger.info("Pipeline completed execution with status: %s", final_state.status.upper())
    except Exception as exc:
        logging.getLogger("app.backend").exception("Unhandled error in pipeline thread:")
        job_db[job_id].update({
            "status": "failed",
            "state": None,
            "error": str(exc),
        })
    finally:
        # Send EOF marker to all listening queues for this job
        queues = log_handler.queues.get(job_id, [])
        for q in list(queues):
            if loop:
                loop.call_soon_threadsafe(q.put_nowait, None)
            else:
                q.put_nowait(None)


@app.post("/api/upload")
def upload_invoice(
    file: UploadFile = File(...),
    schema_prompt: str = Form(None)
):
    """Upload PDF file and launch the background pipeline job."""
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")
    
    job_id = str(uuid.uuid4())
    pdf_filename = f"{job_id}_{file.filename}"
    pdf_path = UPLOADS_DIR / pdf_filename
    
    try:
        with open(pdf_path, "wb") as f:
            f.write(file.file.read())
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded file: {exc}")
    
    # Initialize job state
    job_db[job_id] = {
        "status": "pending",
        "state": None,
        "error": None,
        "filename": file.filename,
    }
    
    # Spawn background thread to run the pipeline
    thread = threading.Thread(
        target=execute_pipeline_task,
        args=(job_id, str(pdf_path), schema_prompt),
        name=f"job-{job_id}"
    )
    thread.start()
    
    return {"job_id": job_id, "filename": file.filename}


@app.get("/api/logs/{job_id}")
async def stream_logs(job_id: str):
    """Server-Sent Events (SSE) endpoint to stream execution logs in real-time."""
    if job_id not in job_db:
        raise HTTPException(status_code=404, detail="Job not found.")

    queue = asyncio.Queue()
    
    # Register queue
    log_handler.queues[job_id].append(queue)
    
    # Pre-populate with any historical logs already written for this job
    for past_msg in log_handler.logs[job_id]:
        queue.put_nowait(past_msg)

    async def log_generator() -> AsyncGenerator[dict, None]:
        try:
            while True:
                # Wait for next log message
                msg = await queue.get()
                if msg is None: # EOF marker
                    yield {"event": "done", "data": "Pipeline execution completed."}
                    break
                yield {"event": "log", "data": msg}
        except asyncio.CancelledError:
            pass
        finally:
            # Unregister queue on disconnect
            if job_id in log_handler.queues:
                if queue in log_handler.queues[job_id]:
                    log_handler.queues[job_id].remove(queue)

    return EventSourceResponse(log_generator())


@app.get("/api/result/{job_id}")
def get_result(job_id: str):
    """Retrieve the final status and result state of the job."""
    if job_id not in job_db:
        raise HTTPException(status_code=404, detail="Job not found.")
    
    job_info = job_db[job_id]
    
    # If completed successfully, read the markdown file to serve its raw contents
    markdown_content = ""
    if job_info["state"] and job_info["state"].get("markdown_path"):
        md_path = Path(job_info["state"]["markdown_path"])
        if md_path.exists():
            try:
                markdown_content = md_path.read_text(encoding="utf-8")
            except Exception as exc:
                markdown_content = f"Error reading markdown file: {exc}"

    return {
        "status": job_info["status"],
        "error": job_info["error"],
        "state": job_info["state"],
        "markdown_content": markdown_content,
        "filename": job_info.get("filename"),
    }


class ChatRequest(BaseModel):
    message: str


@app.post("/api/chat/{job_id}")
def chat_with_document(job_id: str, payload: ChatRequest):
    """Answer questions about the processed document using Gemini API grounded on markdown content."""
    if job_id not in job_db:
        raise HTTPException(status_code=404, detail="Job not found.")
    
    job_info = job_db[job_id]
    if not job_info["state"]:
        raise HTTPException(status_code=400, detail="Document analysis has not completed or failed.")
    
    # Retrieve the extracted markdown content
    markdown_content = ""
    if job_info["state"].get("markdown_path"):
        md_path = Path(job_info["state"]["markdown_path"])
        if md_path.exists():
            try:
                markdown_content = md_path.read_text(encoding="utf-8")
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Failed to read source markdown: {exc}")
                
    if not markdown_content:
        # Fallback to json fields representation
        markdown_content = str(job_info["state"].get("extracted_data"))
        
    api_key = os.getenv("GEMINI_API")
    if not api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API key is not set.")
        
    try:

        
        client = genai.Client(api_key=api_key)
        
        prompt = f"""\
            You are an expert invoice Q&A assistant. You are given the extracted markdown content of an invoice document.
            Your task is to answer the user's question accurately based ONLY on the provided document.

            GROUNDING RULES:
            - Base your answer strictly on the text, tables, and values present in the document.
            - If the question cannot be answered from the document, say "I cannot find the answer to this question in the document." Do NOT make up any answers.
            - Keep your answers concise, clear, and professional.

            ---
            INVOICE DOCUMENT:
            {markdown_content}

            ---
            USER QUESTION:
            {payload.message}
        """
        
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                max_output_tokens=CHAT_MAX_OUTPUT_TOKENS,
                temperature=CHAT_TEMPERATURE,
            ),
        )
        return {"response": response.text.strip()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gemini API call failed: {exc}")


@app.get("/api/documents")
def list_documents():
    """List all uploaded documents with summary stats."""
    docs = []
    for job_id, info in job_db.items():
        state = info.get("state")
        confidence = "low"
        security = "not scanned"
        doc_type = "unknown"
        
        if state:
            confidence = state.get("extracted_data", {}).get("metadata", {}).get("extraction_confidence", "low") if state.get("extracted_data") else "low"
            security = state.get("security_verdict", "not scanned")
            doc_type = state.get("document_type", "unknown")
            
        docs.append({
            "job_id": job_id,
            "filename": info.get("filename") or f"document_{job_id[:8]}.pdf",
            "status": info.get("status"),
            "confidence": confidence,
            "security": security,
            "doc_type": doc_type,
            "error": info.get("error"),
        })
    return docs


@app.delete("/api/documents/{job_id}")
def delete_document(job_id: str):
    info = job_db.pop(job_id, None)
    if not info:
        raise HTTPException(status_code=404, detail="Document not found")
        
    filename = info.get("filename")
    if filename:
        pdf_path = UPLOADS_DIR / f"{job_id}_{filename}"
        if pdf_path.exists():
            pdf_path.unlink()
            
    return {"status": "success", "detail": "Document deleted"}

def format_prefix(key: str) -> str:
    clean = key.replace("_info", "").replace("_details", "").replace("_", " ")
    return clean.title()

def flatten_dict(d: dict, prefix: str = "") -> dict:
    items = {}
    for k, v in d.items():
        k_clean = k.replace("_", " ").title()
        # Avoid redundant prefix: if the cleaned key already starts with the prefix, skip the prefix
        if prefix and k_clean.lower().startswith(prefix.lower()):
            new_key = k_clean
        elif prefix:
            new_key = f"{prefix} - {k_clean}"
        else:
            new_key = k_clean
        if isinstance(v, dict):
            items.update(flatten_dict(v, new_key))
        elif isinstance(v, list):
            if v and isinstance(v[0], dict):
                continue
            items[new_key] = ", ".join(map(str, v))
        else:
            items[new_key] = v
    return items


@app.get("/api/export/csv")
def export_csv(job_ids: str | None = None):
    """Export the processed invoice data into a single flat CSV file."""
    target_ids = []
    if job_ids:
        target_ids = [jid.strip() for jid in job_ids.split(",") if jid.strip()]
        
    jobs_to_export = []
    for job_id, info in job_db.items():
        if target_ids and job_id not in target_ids:
            continue
        if info.get("status") == "summarized" and info.get("state"):
            jobs_to_export.append((job_id, info))
            
    if not jobs_to_export:
        raise HTTPException(
            status_code=400,
            detail="No completed document analysis results found to export."
        )
        
    csv_rows = []
    
    for job_id, info in jobs_to_export:
        state = info["state"]
        extracted = state.get("extracted_data") or {}
        fields = extracted.get("fields") or {}
        
        # 1. Base document row metadata
        doc_base = {
            "Job ID": job_id,
            "Filename": info.get("filename") or "",
            "Document Type": state.get("document_type") or "unknown",
            "Extraction Confidence": extracted.get("metadata", {}).get("extraction_confidence") or state.get("confidence") or "low",
            "Security Verdict": state.get("security_verdict") or "not scanned",
        }
        
        # 2. Flatten document-level fields (excluding lists of dicts)
        doc_fields = {}
        list_fields = {}
        for key, val in fields.items():
            prefix = format_prefix(key)
            if isinstance(val, dict):
                doc_fields.update(flatten_dict(val, prefix))
            elif isinstance(val, list):
                if val and isinstance(val[0], dict):
                    list_fields[prefix] = val
                else:
                    doc_fields[prefix] = ", ".join(map(str, val))
            else:
                doc_fields[prefix] = "" if val is None else val

        # Deduplicate: if "Prefix - X" and "X" both exist, keep "X" and drop the prefixed one
        bare_keys = {k for k in doc_fields if " - " not in k}
        deduped_fields = {}
        for col, val in doc_fields.items():
            if " - " in col:
                bare = col.split(" - ", 1)[1]  # the part after the first " - "
                if bare in bare_keys:
                    # Bare key already exists – skip the prefixed duplicate
                    continue
            deduped_fields[col] = val
        doc_fields = deduped_fields
                
        # 3. Combine with line items / lists of dicts
        if list_fields:
            max_len = max(len(l) for l in list_fields.values())
            for i in range(max_len):
                row = {
                    **doc_base,
                    **doc_fields
                }
                for list_name, items_list in list_fields.items():
                    if i < len(items_list):
                        item = items_list[i]
                        flat_item = flatten_dict(item, f"{list_name} Item")
                        row[f"{list_name} Index"] = i + 1
                        row.update(flat_item)
                csv_rows.append(row)
        else:
            # No lists of dicts (e.g. policy document)
            csv_rows.append({
                **doc_base,
                **doc_fields
            })
            
    # Build unique headers
    std_cols = ["Job ID", "Filename", "Document Type", "Extraction Confidence", "Security Verdict"]
    all_cols = set()
    for row in csv_rows:
        all_cols.update(row.keys())
    remaining_cols = sorted(list(all_cols - set(std_cols)))
    csv_headers = std_cols + remaining_cols
    
    # Write to CSV string
    output = io.StringIO()
    # Add UTF-8 BOM to ensure Excel opens it in UTF-8 directly
    output.write('\ufeff')
    
    writer = csv.DictWriter(output, fieldnames=csv_headers, lineterminator='\n')
    writer.writeheader()
    for row in csv_rows:
        writer.writerow(row)
        
    csv_content = output.getvalue()
    output.close()
    
    # Save a copy to the server's disk
    try:
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        history_path = REPORTS_DIR / f"extracted_documents_{timestamp}.csv"
        history_path.write_text(csv_content, encoding="utf-8")
        
        latest_path = REPORTS_DIR / "extracted_documents.csv"
        latest_path.write_text(csv_content, encoding="utf-8")
        
        logging.getLogger("app.backend").info(
            "Saved CSV export reports to disk: %s and %s", 
            history_path.name, latest_path.name
        )
    except Exception as exc:
        logging.getLogger("app.backend").error("Failed to save CSV export to server disk: %s", exc)
        
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=extracted_documents.csv"}
    )



@app.get("/")
def read_index():
    """Serve the single-page frontend HTML application."""
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="index.html not found.")
    return HTMLResponse(content=index_path.read_text(encoding="utf-8"))
