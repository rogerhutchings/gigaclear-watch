"""Command line interface for offline archive evidence analysis."""

import argparse
import sqlite3
import sys
from pathlib import Path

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
    print(f"Review issues: {stats['review_issues']}")
    print(f"Processing duration: {stats['processing_ms']} ms")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Inventory and verify archived Gigaclear evidence offline."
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
    parser.add_argument(
        "--summary", action="store_true", help="Read the existing analysis database"
    )
    args = parser.parse_args(argv)
    try:
        if args.summary:
            if args.archive != DEFAULT_ARCHIVE:
                parser.error("--archive is only used when running analysis")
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
