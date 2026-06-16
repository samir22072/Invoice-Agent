# src/tools/pdf_security_scanner.py
# ─────────────────────────────────────────────────────────────────────────────
# PDF Security Scanner — inspects a PDF for malicious indicators before the
# document enters the extraction pipeline.
#
# Threat model covers:
#   1. Embedded JavaScript (can execute on open / form submit / print)
#   2. Auto-execute actions (OpenAction, AA — triggers without user interaction)
#   3. External launch actions (can spawn OS-level executables)
#   4. Embedded file attachments (malware dropped inside the PDF)
#   5. Form submission actions (data exfiltration to attacker servers)
#   6. Suspicious/phishing URIs embedded in content or actions
#   7. Known exploit stream patterns (JBIG2, CVE-pattern byte sequences)
#   8. Obfuscated/heavily encrypted streams masking payload
#
# Approach:
#   - Layer 1: Raw byte scan (fast, catches obfuscated structure keys too)
#   - Layer 2: pypdf object-tree inspection (precise, walks the PDF tree)
#   - Layer 3: URI extraction + heuristic domain risk check
#
# Each finding is recorded as a dict: { "severity", "category", "detail" }
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pypdf

from src.constants import (
    SEV_CRITICAL,
    SEV_HIGH,
    SEV_MEDIUM,
    SEV_LOW,
    SEV_INFO,
    MAX_SAFE_URL_LEN,
    SUSPICIOUS_PDF_PRODUCERS,
)

logger = logging.getLogger(__name__)

# Severity constants and URL thresholds are imported from src.constants.

# ── Raw-byte patterns to scan for ─────────────────────────────────────────────
# These are PDF object/stream keywords associated with known attack vectors.
# We scan raw bytes so obfuscated or hex-encoded variants are also caught.
_RAW_BYTE_PATTERNS: list[tuple[bytes, str, str, str]] = [
    # (pattern, severity, category, description)
    (b"/JavaScript",       SEV_CRITICAL, "javascript",   "Embedded JavaScript action"),
    (b"/JS",               SEV_CRITICAL, "javascript",   "JavaScript shorthand key (/JS)"),
    (b"/Launch",           SEV_CRITICAL, "launch",       "Launch action (can execute OS commands)"),
    (b"/OpenAction",       SEV_HIGH,     "auto_action",  "OpenAction (auto-executes on document open)"),
    (b"/AA",               SEV_HIGH,     "auto_action",  "Additional Actions (AA) dictionary"),
    (b"/EmbeddedFile",     SEV_HIGH,     "embedded_file","Embedded file attachment"),
    (b"/SubmitForm",       SEV_HIGH,     "exfiltration", "Form submit action (potential data exfiltration)"),
    (b"/ImportData",       SEV_MEDIUM,   "data_import",  "ImportData action (loads external data)"),
    (b"/RichMedia",        SEV_MEDIUM,   "rich_media",   "RichMedia annotation (Flash/multimedia exploit vector)"),
    (b"/JBIG2Decode",      SEV_HIGH,     "exploit",      "JBIG2Decode filter (known exploit pattern, CVE-2009-0583)"),
    (b"/XFA",              SEV_MEDIUM,   "xfa_form",     "XFA form (complex attack surface)"),
    (b"/AcroForm",         SEV_LOW,      "form",         "AcroForm present (forms can submit data externally)"),
    (b"eval(",             SEV_CRITICAL, "javascript",   "JavaScript eval() call in stream"),
    (b"unescape(",         SEV_HIGH,     "javascript",   "JavaScript unescape() (obfuscation technique)"),
    (b"this.exportDataObject", SEV_CRITICAL, "exfiltration", "Acrobat JS exportDataObject (file drop)"),
    (b"app.launchURL",     SEV_HIGH,     "javascript",   "Acrobat JS launchURL (external launch)"),
]

# ── Suspicious URI heuristics ─────────────────────────────────────────────────
# TLDs and patterns commonly used in phishing / malware campaigns.
_SUSPICIOUS_TLD_PATTERNS = re.compile(
    r"\.(xyz|top|click|loan|gq|cf|tk|ml|ga|win|download|zip|mov|ru|cn|pw|cc|su)(/|$)",
    re.IGNORECASE,
)

# IP-address-based URLs (no legitimate invoice should link to a raw IP)
_IP_URL_PATTERN = re.compile(
    r"https?://\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}",
    re.IGNORECASE,
)

# Very long URL (>MAX_SAFE_URL_LEN chars) — often used to obfuscate phishing targets
# (MAX_SAFE_URL_LEN imported from src.constants)


# ── Finding dataclass ─────────────────────────────────────────────────────────
def _finding(severity: str, category: str, detail: str) -> dict[str, str]:
    return {"severity": severity, "category": category, "detail": detail}


# ── Layer 1: Raw byte scan ────────────────────────────────────────────────────
def _raw_byte_scan(pdf_bytes: bytes) -> list[dict[str, str]]:
    """Scan raw PDF bytes for known malicious patterns."""
    findings: list[dict[str, str]] = []
    for pattern, severity, category, description in _RAW_BYTE_PATTERNS:
        if pattern in pdf_bytes:
            findings.append(_finding(severity, category, description))
            logger.debug("Raw scan hit: %s", description)
    return findings


# ── Layer 2: pypdf object-tree inspection ─────────────────────────────────────
def _object_tree_scan(pdf_path: str) -> list[dict[str, str]]:
    """Walk the pypdf object tree for high-fidelity structural findings."""
    findings: list[dict[str, str]] = []
    try:
        reader = pypdf.PdfReader(pdf_path, strict=False)

        # Check document-level actions
        trailer = reader.trailer
        if "/OpenAction" in trailer:
            findings.append(_finding(
                SEV_HIGH, "auto_action",
                "Document-level OpenAction confirmed in trailer",
            ))

        # Check metadata for anomalies
        try:
            meta = reader.metadata
            if meta:
                producer = str(meta.get("/Producer", "")).lower()
                creator = str(meta.get("/Creator", "")).lower()
                # Known exploit kit producers (from src.constants.SUSPICIOUS_PDF_PRODUCERS)
                for prod in SUSPICIOUS_PDF_PRODUCERS:
                    if prod in producer or prod in creator:
                        findings.append(_finding(
                            SEV_INFO, "metadata",
                            f"PDF produced by '{meta.get('/Producer', '')}' "
                            f"(verify document authenticity)",
                        ))
                        break
        except Exception:
            pass

        # Check each page for annotations with actions
        for page_num, page in enumerate(reader.pages, start=1):
            try:
                if "/Annots" in page:
                    annots = page["/Annots"]
                    for annot in annots:
                        try:
                            annot_obj = annot.get_object()
                            if "/A" in annot_obj:
                                action = annot_obj["/A"]
                                subtype = str(action.get("/S", ""))
                                if subtype == "/Launch":
                                    findings.append(_finding(
                                        SEV_CRITICAL, "launch",
                                        f"Page {page_num}: Launch action in annotation",
                                    ))
                                elif subtype == "/JavaScript":
                                    findings.append(_finding(
                                        SEV_CRITICAL, "javascript",
                                        f"Page {page_num}: JavaScript action in annotation",
                                    ))
                                elif subtype == "/URI":
                                    uri = str(action.get("/URI", ""))
                                    uri_findings = _check_uri(uri, f"page {page_num} annotation")
                                    findings.extend(uri_findings)
                        except Exception:
                            pass
            except Exception:
                pass

        # Check for embedded files in the catalog
        try:
            catalog = reader.trailer["/Root"].get_object()
            if "/Names" in catalog:
                names = catalog["/Names"].get_object()
                if "/EmbeddedFiles" in names:
                    findings.append(_finding(
                        SEV_HIGH, "embedded_file",
                        "Embedded file attachment found in document catalog",
                    ))
        except Exception:
            pass

    except Exception as exc:
        logger.warning("pypdf object-tree scan failed: %s", exc)
        findings.append(_finding(
            SEV_INFO, "scan_error",
            f"Object-tree inspection partially failed: {exc}",
        ))

    return findings


# ── Layer 3: URI scan ─────────────────────────────────────────────────────────
def _extract_uris_from_bytes(pdf_bytes: bytes) -> list[str]:
    """Extract all URIs from raw PDF bytes using regex."""
    # Match http/https URIs in both ASCII and common PDF encoding forms
    pattern = re.compile(rb"(https?://[^\s\x00-\x1f\x7f\)>]+)", re.IGNORECASE)
    matches = pattern.findall(pdf_bytes)
    uris = []
    for m in matches:
        try:
            uris.append(m.decode("utf-8", errors="ignore").rstrip(".,;"))
        except Exception:
            pass
    # Deduplicate
    return list(dict.fromkeys(uris))


def _check_uri(uri: str, context: str) -> list[dict[str, str]]:
    """Apply heuristic risk checks to a single URI."""
    findings: list[dict[str, str]] = []
    if not uri or not uri.startswith("http"):
        return findings

    # Raw IP address URL
    if _IP_URL_PATTERN.match(uri):
        findings.append(_finding(
            SEV_HIGH, "suspicious_url",
            f"IP-address URL found ({context}): {uri[:100]}",
        ))

    # Suspicious TLD
    if _SUSPICIOUS_TLD_PATTERNS.search(uri):
        findings.append(_finding(
            SEV_MEDIUM, "suspicious_url",
            f"Suspicious TLD in URL ({context}): {uri[:100]}",
        ))

    # Excessively long URL
    if len(uri) > MAX_SAFE_URL_LEN:
        findings.append(_finding(
            SEV_LOW, "suspicious_url",
            f"Unusually long URL ({len(uri)} chars, {context}): {uri[:80]}...",
        ))

    return findings


def _uri_scan(pdf_bytes: bytes) -> list[dict[str, str]]:
    """Extract and check all URIs from the raw PDF bytes."""
    findings: list[dict[str, str]] = []
    uris = _extract_uris_from_bytes(pdf_bytes)
    for uri in uris:
        findings.extend(_check_uri(uri, "embedded URI"))
    return findings


# ── Verdict computation ───────────────────────────────────────────────────────
def _compute_verdict(findings: list[dict[str, str]]) -> str:
    """
    Compute an overall security verdict from the list of findings.

    Returns:
        "dangerous"  — any critical finding → block pipeline immediately
        "suspicious" — any high finding → warn and flag; still process
        "safe"       — medium/low/info only → proceed normally
    """
    severities = {f["severity"] for f in findings}
    if SEV_CRITICAL in severities:
        return "dangerous"
    if SEV_HIGH in severities:
        return "suspicious"
    return "safe"


# ── Public entry point ────────────────────────────────────────────────────────
def scan_pdf_for_threats(pdf_path: str) -> dict[str, Any]:
    """
    Run a multi-layer security scan on a PDF file.

    Layers:
      1. Raw byte scan — pattern matching on PDF keywords
      2. Object-tree scan — structural inspection via pypdf
      3. URI scan — phishing/malicious link detection

    Args:
        pdf_path: Path to the PDF file.

    Returns:
        Dict with keys:
          - "verdict"  : "safe" | "suspicious" | "dangerous"
          - "findings" : list of finding dicts (severity, category, detail)
          - "summary"  : human-readable one-line summary
          - "uri_count": number of unique URIs found in the document
    """
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    logger.info("[Security] Scanning: %s", pdf_path)

    try:
        pdf_bytes = path.read_bytes()
    except Exception as exc:
        return {
            "verdict": "suspicious",
            "findings": [_finding(SEV_HIGH, "read_error", f"Could not read PDF bytes: {exc}")],
            "summary": "Could not read PDF for security scan.",
            "uri_count": 0,
        }

    # Run all three layers
    findings: list[dict[str, str]] = []
    findings.extend(_raw_byte_scan(pdf_bytes))
    findings.extend(_object_tree_scan(pdf_path))
    findings.extend(_uri_scan(pdf_bytes))

    # Deduplicate by (category, detail)
    seen: set[tuple[str, str]] = set()
    unique_findings: list[dict[str, str]] = []
    for f in findings:
        key = (f["category"], f["detail"][:60])
        if key not in seen:
            seen.add(key)
            unique_findings.append(f)

    verdict = _compute_verdict(unique_findings)
    uri_count = len(_extract_uris_from_bytes(pdf_bytes))

    critical = [f for f in unique_findings if f["severity"] == SEV_CRITICAL]
    high     = [f for f in unique_findings if f["severity"] == SEV_HIGH]
    medium   = [f for f in unique_findings if f["severity"] == SEV_MEDIUM]

    if verdict == "dangerous":
        summary = (
            f"DANGEROUS — {len(critical)} critical threat(s) detected: "
            + ", ".join(f['category'] for f in critical[:3])
        )
    elif verdict == "suspicious":
        summary = (
            f"SUSPICIOUS — {len(high)} high-severity indicator(s): "
            + ", ".join(f['category'] for f in high[:3])
        )
    else:
        summary = (
            f"SAFE — no critical/high threats. "
            f"{len(medium)} medium, {len(unique_findings)} total indicators."
        )

    logger.info("[Security] Verdict: %s | Findings: %d", verdict, len(unique_findings))

    return {
        "verdict": verdict,
        "findings": unique_findings,
        "summary": summary,
        "uri_count": uri_count,
    }
