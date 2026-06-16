#!/usr/bin/env python3
# main.py
# ─────────────────────────────────────────────────────────────────────────────
# CLI entry point for the Invoice PDF Analysis multi-agent system.
#
# Usage:
#   # Single file
#   python main.py --file invoices/invoice.pdf
#
#   # Batch mode (all PDFs in a directory)
#   python main.py --batch invoices/
#
#   # Verbose logging
#   python main.py --file invoices/invoice.pdf --verbose
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from src.workflows.invoice_pipeline import run_pipeline
from src.constants import BATCH_COOLDOWN_SECONDS, LOG_FORMAT, LOG_DATEFMT, NOISY_LOGGERS

# ── Logging setup ─────────────────────────────────────────────────────────────
def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        format=LOG_FORMAT,
        datefmt=LOG_DATEFMT,
        level=level,
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    # Quieten noisy third-party loggers unless in verbose mode
    if not verbose:
        for noisy in NOISY_LOGGERS:
            logging.getLogger(noisy).setLevel(logging.WARNING)


logger = logging.getLogger("main")


# ── Result pretty-printer ─────────────────────────────────────────────────────
def _print_result(state) -> None:
    """Print a human-readable summary of the pipeline result."""
    verdict_icon = {
        "safe":       "🟢",
        "suspicious": "🟡",
        "dangerous":  "🔴",
    }.get(state.security_verdict or "", "⚪")

    print("\n" + "═" * 60)
    print(f"  Invoice : {state.invoice_name}")
    print(f"  Status  : {state.status.upper()}")
    print(f"  Security: {verdict_icon} {(state.security_verdict or 'not scanned').upper()}")
    if state.security_summary:
        print(f"            {state.security_summary}")
    if state.security_findings:
        critical = sum(1 for f in state.security_findings if f["severity"] == "critical")
        high     = sum(1 for f in state.security_findings if f["severity"] == "high")
        medium   = sum(1 for f in state.security_findings if f["severity"] == "medium")
        print(f"  Findings: {len(state.security_findings)} total "
              f"(critical={critical}, high={high}, medium={medium})")

    if state.status == "blocked":
        print(f"\n  ⛔  BLOCKED — {state.error}")
        print("═" * 60 + "\n")
        return

    print(f"  Doc type: {state.document_type or 'N/A'}")
    print(f"  MD file : {state.markdown_path or 'N/A'}")

    if state.error:
        print(f"  ⚠  Error : {state.error}")

    if state.extracted_data:
        meta = state.extracted_data.get("metadata", {})
        fields = state.extracted_data.get("fields", {})
        print(f"\n  Extraction confidence : {meta.get('extraction_confidence', 'N/A')}")
        if meta.get("notes"):
            print(f"  Notes                : {meta['notes']}")
        print(f"\n  Sections discovered  : {list(fields.keys())}")
        print("\n  Full extracted data:")
        print(json.dumps(state.extracted_data, indent=4, ensure_ascii=False))

    print("═" * 60 + "\n")


# ── Single-file mode ──────────────────────────────────────────────────────────
def _run_single(pdf_path: str) -> int:
    """Process one PDF. Returns exit code (0=success, 1=failure)."""
    logger.info("Processing single file: %s", pdf_path)
    t0 = time.perf_counter()
    state = run_pipeline(pdf_path)
    elapsed = time.perf_counter() - t0

    _print_result(state)
    logger.info("Completed in %.2fs", elapsed)
    return 0 if state.status == "summarized" else 1


# ── Batch mode ────────────────────────────────────────────────────────────────
def _run_batch(directory: str) -> int:
    """Process all PDFs in a directory. Returns 0 if all succeed, 1 if any fail."""
    dir_path = Path(directory)
    if not dir_path.is_dir():
        logger.error("'%s' is not a valid directory.", directory)
        return 1

    pdf_files = sorted(dir_path.glob("*.pdf"))
    if not pdf_files:
        logger.warning("No PDF files found in '%s'.", directory)
        return 0

    logger.info("Batch mode: found %d PDF(s) in '%s'.", len(pdf_files), directory)

    results: list[tuple[str, str]] = []  # (name, status)
    any_failed = False
    total_t0 = time.perf_counter()

    for idx, pdf_file in enumerate(pdf_files):
        logger.info("─" * 50)
        t0 = time.perf_counter()
        state = run_pipeline(str(pdf_file))
        elapsed = time.perf_counter() - t0
        results.append((state.invoice_name, state.status))
        _print_result(state)
        logger.info("'%s' completed in %.2fs", state.invoice_name, elapsed)
        if state.status != "summarized":
            any_failed = True
        
        # Apply a small cooldown sleep between consecutive files to prevent API rate limits (503s)
        if idx < len(pdf_files) - 1:
            cooldown = BATCH_COOLDOWN_SECONDS
            logger.info("Cooldown: waiting %ds before next file...", cooldown)
            time.sleep(cooldown)

    total_elapsed = time.perf_counter() - total_t0

    # ── Batch summary ─────────────────────────────────────────────────────────
    print("\n" + "═" * 60)
    print(f"  BATCH SUMMARY  ({len(pdf_files)} files, {total_elapsed:.1f}s total)")
    print("─" * 60)
    for name, status in results:
        icon = "✅" if status == "summarized" else "❌"
        print(f"  {icon}  {name:<40}  {status}")
    print("═" * 60 + "\n")

    return 1 if any_failed else 0


# ── Argument parser ───────────────────────────────────────────────────────────
def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="invoice-analyzer",
        description="Multi-agent LLM invoice PDF analysis system.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --file invoices/invoice.pdf
  python main.py --batch invoices/
  python main.py --file invoices/invoice.pdf --verbose
        """,
    )

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--file", metavar="PATH", help="Path to a single PDF to analyze.")
    mode.add_argument("--batch", metavar="DIR", help="Directory of PDFs to process in batch.")

    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable debug-level logging.",
    )
    return parser


# ── Entry point ───────────────────────────────────────────────────────────────
def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()

    _setup_logging(args.verbose)

    if args.file:
        sys.exit(_run_single(args.file))
    elif args.batch:
        sys.exit(_run_batch(args.batch))


if __name__ == "__main__":
    main()
