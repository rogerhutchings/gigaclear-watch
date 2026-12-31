"""Executable compatibility entrypoint for Gigaclear Watch."""

from gigaclear_watch.archive import (
    check,
    enforce_foreign_keys,
    initialise,
    save_snapshot,
)
from gigaclear_watch.cli import main
from gigaclear_watch.collector import backfill_discovery, collect, fetch
from gigaclear_watch.discovery import INDEX, ORIGIN, SITEMAP, canonical
from gigaclear_watch.evidence import (
    ContentEvidence,
    EvidenceError,
    StructuralEvidence,
    read_content_version,
    read_structural_snapshot,
    verified_body,
)
from gigaclear_watch.parsing import (
    STRUCTURAL_ATTRIBUTES,
    STRUCTURAL_TAGS,
    STRUCTURAL_VERSION,
    parse,
    parse_document,
    parsed_response,
    resolve_href,
    structural_events,
    structural_fingerprint,
)
from gigaclear_watch.reporting import export, summary

__all__ = [
    "INDEX",
    "ORIGIN",
    "SITEMAP",
    "STRUCTURAL_ATTRIBUTES",
    "STRUCTURAL_TAGS",
    "STRUCTURAL_VERSION",
    "ContentEvidence",
    "EvidenceError",
    "StructuralEvidence",
    "backfill_discovery",
    "canonical",
    "check",
    "collect",
    "enforce_foreign_keys",
    "export",
    "fetch",
    "initialise",
    "main",
    "parse",
    "parse_document",
    "parsed_response",
    "read_content_version",
    "read_structural_snapshot",
    "resolve_href",
    "save_snapshot",
    "structural_events",
    "structural_fingerprint",
    "summary",
    "verified_body",
]

if __name__ == "__main__":
    raise SystemExit(main())
