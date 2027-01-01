"""Command line interface for offline archive evidence analysis."""

import argparse
import sqlite3
import sys
from pathlib import Path

from .classification import CATEGORIES, LABELS
from .eligibility_report import eligibility_report
from .reporting import classification_report
from .runner import (
    DEFAULT_ANALYSIS,
    DEFAULT_ARCHIVE,
    AnalysisError,
    analysis_summary,
    rebuild_analysis,
)


def _print_stats(stats):
    print(f"Source archive: {stats['source_archive_id']}")
    print(f"Source URLs: {stats['source_urls']}")
    print(f"Retained content versions: {stats['content_versions']}")
    print(f"Structural snapshots: {stats['structural_snapshots']}")
    print(f"Distinct retained response bodies: {stats['distinct_response_bodies']}")
    print(f"Verified evidence records: {stats['verified_evidence']}")
    print(f"Missing evidence records: {stats['missing_evidence']}")
    print(f"Corrupt evidence records: {stats['corrupt_evidence']}")
    print(f"Review issues: {stats['review_issues']} (evidence integrity)")
    if "classification_review_issues" in stats:
        print(f"Classification review issues: {stats['classification_review_issues']}")
    print(f"Processing duration: {stats['processing_ms']} ms")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Verify and classify archived Gigaclear documents offline."
    )
    parser.add_argument(
        "--archive", type=Path, default=DEFAULT_ARCHIVE, help="Read-only source archive"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_ANALYSIS,
        help="Derived analysis database",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--summary", action="store_true", help="Read the existing analysis database"
    )
    mode.add_argument(
        "--classifications", action="store_true", help="Summarise classifications"
    )
    mode.add_argument(
        "--documents", action="store_true", help="List the document inventory"
    )
    mode.add_argument(
        "--explain",
        metavar="URL_OR_EVIDENCE_KEY",
        help="Show the rationale for a document",
    )
    mode.add_argument(
        "--eligibility",
        action="store_true",
        help="Summarise eligibility in the source archive",
    )
    mode.add_argument(
        "--explain-eligibility",
        metavar="URL_OR_EVIDENCE_KEY",
        help="Explain eligibility and scope for an archived document",
    )
    mode.add_argument(
        "--eligibility-json",
        action="store_true",
        help="Export the full eligibility inventory as JSON",
    )
    parser.add_argument(
        "--history", action="store_true", help="Include all retained content versions"
    )
    parser.add_argument(
        "--category", choices=CATEGORIES, help="Filter documents by primary category"
    )
    parser.add_argument(
        "--label", choices=LABELS, help="Filter documents by secondary label"
    )
    parser.add_argument(
        "--review", action="store_true", help="Show documents that require review"
    )
    parser.add_argument(
        "--csv", action="store_true", help="Write the document inventory as CSV"
    )
    args = parser.parse_args(argv)
    report = args.classifications or args.documents or args.explain is not None
    if args.archive != DEFAULT_ARCHIVE and (args.summary or report):
        parser.error("--archive applies to rebuilds and eligibility reports")
    if args.history and not report:
        parser.error("--history requires --classifications, --documents or --explain")
    if (args.category or args.label or args.review or args.csv) and not args.documents:
        parser.error("--category, --label, --review and --csv require --documents")
    try:
        if (
            args.eligibility
            or args.eligibility_json
            or args.explain_eligibility is not None
        ):
            eligibility_report(
                args.archive,
                export=args.eligibility_json,
                explain=args.explain_eligibility,
            )
            return 0
        if report:
            classification_report(
                args.output,
                summary=args.classifications,
                history=args.history,
                category=args.category,
                label=args.label,
                review=args.review,
                explain=args.explain,
                as_csv=args.csv,
            )
            return 0
        if args.summary:
            stats = analysis_summary(args.output)
        else:
            stats = rebuild_analysis(args.archive, args.output)
        _print_stats(stats)
        return 2 if not args.summary and stats["review_issues"] else 0
    except (AnalysisError, OSError, ValueError, sqlite3.Error) as error:
        print(f"Analysis failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
