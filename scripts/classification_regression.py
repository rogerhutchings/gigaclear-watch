"""Check the current classifier against independently reviewed archive versions."""

import argparse
import csv
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from gigaclear_watch.analysis.database import connect_read_only
from gigaclear_watch.analysis.runner import rebuild_analysis

DEFAULT_FIXTURE = (
    Path(__file__).resolve().parents[1] / "tests/fixtures/reviewed_classifications.csv"
)
REQUIRED_COLUMNS = {"url", "content_digest", "expected_primary", "baseline_ruleset"}
OPTIONAL_COLUMNS = {"required_labels", "forbidden_labels", "review_notes"}
IDENTIFIER = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


@dataclass(frozen=True)
class ReviewedVersion:
    primary: str
    baseline_ruleset: str
    required_labels: frozenset[str]
    forbidden_labels: frozenset[str]


@dataclass
class ClassifiedVersion:
    status: str
    primary: str | None = None
    labels: set[str] = field(default_factory=set)


def _labels(value):
    labels = value.split()
    if len(labels) != len(set(labels)) or not all(
        IDENTIFIER.fullmatch(label) for label in labels
    ):
        raise ValueError("invalid or duplicate secondary label")
    return frozenset(labels)


def load_fixture(path):
    """Load expectations keyed by canonical URL and normalized content digest."""
    reviewed = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        columns = reader.fieldnames or []
        if (
            len(columns) != len(set(columns))
            or not REQUIRED_COLUMNS
            <= set(columns)
            <= REQUIRED_COLUMNS | OPTIONAL_COLUMNS
        ):
            raise ValueError(f"{path}: invalid fixture header")
        for row in reader:
            try:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError("wrong number of fields")
                url, digest = row["url"], row["content_digest"]
                if not re.fullmatch(
                    r"https://www\.gigaclear\.com(?:/[A-Za-z0-9_-]+)+", url
                ):
                    raise ValueError("expected a canonical Gigaclear URL")
                if not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise ValueError("expected a lowercase SHA-256 content digest")
                if not IDENTIFIER.fullmatch(row["expected_primary"]):
                    raise ValueError("invalid primary category identifier")
                if not re.fullmatch(
                    r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?", row["baseline_ruleset"]
                ):
                    raise ValueError("invalid baseline ruleset version")
                required = _labels(row.get("required_labels", ""))
                forbidden = _labels(row.get("forbidden_labels", ""))
                if required & forbidden:
                    raise ValueError("a secondary label is both required and forbidden")
                key = (url, digest)
                if key in reviewed:
                    raise ValueError("duplicate URL and content digest")
                reviewed[key] = ReviewedVersion(
                    row["expected_primary"],
                    row["baseline_ruleset"],
                    required,
                    forbidden,
                )
            except ValueError as error:
                raise ValueError(f"{path}:{reader.line_num}: {error}") from error
    if not reviewed:
        raise ValueError(f"{path}: no reviewed versions")
    return reviewed


def _read_classifications(path):
    versions = {}
    with closing(connect_read_only(path)) as db:
        for url, digest, status, kind, label in db.execute(
            """
            SELECT d.url,v.content_digest,e.verification_status,c.label_kind,c.label
            FROM document_versions v
            JOIN documents d USING(document_key)
            JOIN evidence e USING(evidence_key)
            LEFT JOIN classifications c USING(evidence_key)
            ORDER BY d.url,v.content_digest,c.label_kind,c.label
            """
        ):
            version = versions.setdefault((url, digest), ClassifiedVersion(status))
            if kind == "primary":
                version.primary = label
            elif kind == "secondary":
                version.labels.add(label)
    return versions


def _report(reviewed, versions, *, strict):
    matches = mismatches = missing_labels = forbidden_labels = 0
    unavailable = unreviewed = 0
    for (url, digest), expected in sorted(reviewed.items()):
        version = versions.get((url, digest))
        if version is None or version.status != "verified":
            unavailable += 1
            reason = (
                "version absent" if version is None else f"{version.status} evidence"
            )
            print(f"UNAVAILABLE {url} [{digest}] ({reason})")
            continue
        if version.primary == expected.primary:
            matches += 1
        else:
            mismatches += 1
            print(
                f"PRIMARY MISMATCH {url} [{digest}] expected {expected.primary}, "
                f"got {version.primary or '(no primary classification)'}"
            )
        missing = expected.required_labels - version.labels
        if missing:
            missing_labels += len(missing)
            print(f"MISSING LABELS {url} [{digest}] {', '.join(sorted(missing))}")
        unexpected = expected.forbidden_labels & version.labels
        if unexpected:
            forbidden_labels += len(unexpected)
            print(f"FORBIDDEN LABELS {url} [{digest}] {', '.join(sorted(unexpected))}")

    for (url, digest), version in versions.items():
        if (url, digest) not in reviewed:
            unreviewed += 1
            print(f"UNREVIEWED {url} [{digest}] ({version.primary or version.status})")

    covered = matches + mismatches
    baselines = ", ".join(
        sorted({version.baseline_ruleset for version in reviewed.values()})
    )
    print(
        f"Reviewed coverage: {covered}/{len(reviewed)} content versions (baseline ruleset: {baselines})"
    )
    print(f"Primary matches: {matches}")
    print(f"Primary mismatches: {mismatches}")
    print(f"Missing required labels: {missing_labels}")
    print(f"Present forbidden labels: {forbidden_labels}")
    print(f"Unavailable reviewed versions: {unavailable}")
    print(f"Unreviewed content versions: {unreviewed}")
    coverage_failure = covered == 0 or (strict and unavailable > 0)
    if covered == 0:
        print("No reviewed content versions could be verified.")
    elif unavailable:
        print("Strict coverage failed." if strict else "Partial coverage.")
    if mismatches or missing_labels or forbidden_labels:
        return 1
    return 2 if coverage_failure else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Source SQLite archive")
    parser.add_argument(
        "--fixture", type=Path, default=DEFAULT_FIXTURE, help="Reviewed CSV"
    )
    parser.add_argument(
        "--strict", action="store_true", help="Require complete reviewed coverage"
    )
    args = parser.parse_args(argv)
    try:
        reviewed = load_fixture(args.fixture.expanduser())
        with TemporaryDirectory(
            prefix="gigaclear-classification-regression-"
        ) as directory:
            output = Path(directory) / "analysis.sqlite3"
            stats = rebuild_analysis(args.archive, output)
            versions = _read_classifications(output)
    except (ValueError, OSError, sqlite3.Error, csv.Error) as error:
        print(f"Classification regression check failed: {error}", file=sys.stderr)
        return 2
    print(f"Archive evidence integrity issues: {stats['review_issues']}")
    return _report(reviewed, versions, strict=args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
