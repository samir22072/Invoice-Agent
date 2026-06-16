# src/agents/security_agent.py
# ─────────────────────────────────────────────────────────────────────────────
# Security Agent — runs BEFORE the Classifier in the pipeline.
#
# Scans the PDF for malicious content and sets state.security_verdict:
#   "safe"       → pipeline continues normally
#   "suspicious" → pipeline continues WITH a warning flag in state
#   "dangerous"  → pipeline HALTS (status=blocked), no LLM calls made
#
# This agent makes NO LLM calls — it is a pure deterministic security gate.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging

from src.models.state import InvoiceState
from src.tools.pdf_security_scanner import scan_pdf_for_threats

logger = logging.getLogger(__name__)


def security_node(state: InvoiceState) -> InvoiceState:
    """
    LangGraph node: scan the PDF for malicious indicators before any
    extraction or LLM processing begins.

    Verdict logic:
      - "dangerous"  → sets status="blocked", error=summary. Pipeline ends.
      - "suspicious" → sets status="classified" after scan; pipeline continues
                       with security_verdict="suspicious" in state for audit.
      - "safe"       → pipeline continues normally.

    Args:
        state: Current InvoiceState (only pdf_path is required).

    Returns:
        Updated InvoiceState with security fields populated.
    """
    logger.info("[Security] Starting scan: %s", state.pdf_path)

    try:
        scan_result = scan_pdf_for_threats(state.pdf_path)
    except FileNotFoundError as exc:
        logger.error("[Security] %s", exc)
        return state.model_copy(update={"error": str(exc), "status": "failed"})
    except Exception as exc:
        # Scan failure is treated as suspicious — do not blindly trust an
        # unscanned document.
        logger.warning("[Security] Scan failed: %s — treating as suspicious.", exc)
        scan_result = {
            "verdict": "suspicious",
            "findings": [{"severity": "high", "category": "scan_error",
                          "detail": f"Security scan failed: {exc}"}],
            "summary": f"Security scan could not complete: {exc}",
            "uri_count": 0,
        }

    verdict  = scan_result["verdict"]
    findings = scan_result["findings"]
    summary  = scan_result["summary"]

    # Log all non-info findings
    for f in findings:
        if f["severity"] in ("critical", "high"):
            logger.warning(
                "[Security] %-8s  [%-15s]  %s",
                f["severity"].upper(), f["category"], f["detail"],
            )
        elif f["severity"] == "medium":
            logger.info(
                "[Security] %-8s  [%-15s]  %s",
                f["severity"].upper(), f["category"], f["detail"],
            )

    logger.info("[Security] Verdict: %s — %s", verdict.upper(), summary)

    if verdict == "dangerous":
        logger.error(
            "[Security] BLOCKING pipeline — critical threats detected in '%s'.",
            state.pdf_path,
        )
        return state.model_copy(
            update={
                "security_verdict": verdict,
                "security_findings": findings,
                "security_summary": summary,
                "error": f"BLOCKED — {summary}",
                "status": "blocked",
            }
        )

    # suspicious or safe — continue pipeline, findings recorded for audit
    return state.model_copy(
        update={
            "security_verdict": verdict,
            "security_findings": findings,
            "security_summary": summary,
            # status stays "pending" so the next node (classifier) proceeds
        }
    )
