import csv
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from gigaclear_watch import archive
from scripts.classification_regression import load_fixture, main

URL = "https://www.gigaclear.com/residential-terms-conditions/example"
OTHER_URL = URL + "-other"
MONTHLY = (
    b"<title>August 2032 offer | Gigaclear</title><main><h1>August 2032</h1>"
    b"<p>Advertised prices only apply to new residential customers who place a "
    b"qualifying order during the promotional period.</p></main>"
)
TARGETED = MONTHLY.replace(b"<h1>August", b"<h1>Exclusive Offer August")
HEADER = (
    "url",
    "content_digest",
    "expected_primary",
    "baseline_ruleset",
    "required_labels",
    "forbidden_labels",
    "review_notes",
)


def _archive(path, *pages):
    digests = []
    with closing(sqlite3.connect(path)) as db:
        archive.initialise(db)
        for url, body in pages:
            archive.check(db, url, "index", lambda _, body=body: body)
            (digest,) = db.execute(
                "SELECT digest FROM checks WHERE url=? ORDER BY id DESC LIMIT 1", (url,)
            ).fetchone()
            digests.append(digest)
    return digests


def _fixture(path, *rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADER)
        writer.writerows(rows)
    return path


def _review(url, digest, primary="monthly_campaign", required="", forbidden=""):
    # The fixture's ruleset records review history and may differ from the current one.
    return url, digest, primary, "0.0.0", required, forbidden, ""


def _run(archive_path, fixture, *options):
    return main([str(archive_path), "--fixture", str(fixture), *options])


def test_committed_fixture_is_valid():
    fixture = Path(__file__).parent / "fixtures/reviewed_classifications.csv"
    assert len(load_fixture(fixture)) >= 78


def test_matches_under_strict_coverage_even_after_ruleset_version_changes(
    tmp_path, capsys
):
    source = tmp_path / "archive.sqlite"
    (digest,) = _archive(source, (URL, MONTHLY))
    fixture = _fixture(
        tmp_path / "review.csv",
        _review(URL, digest, required="new_customer", forbidden="black_friday"),
    )
    before = source.read_bytes()
    assert _run(source, fixture, "--strict") == 0
    assert source.read_bytes() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "archive.sqlite",
        "review.csv",
    ]
    output = capsys.readouterr().out
    assert "Reviewed coverage: 1/1" in output
    assert "Primary matches: 1" in output
    assert "Unavailable reviewed versions: 0" in output
    assert "Unreviewed content versions: 0" in output


@pytest.mark.parametrize(
    ("primary", "required", "forbidden", "detail", "count"),
    [
        ("navigation", "", "", "PRIMARY MISMATCH", "Primary mismatches: 1"),
        (
            "monthly_campaign",
            "gift_card",
            "",
            "MISSING LABELS",
            "Missing required labels: 1",
        ),
        (
            "monthly_campaign",
            "",
            "new_customer",
            "FORBIDDEN LABELS",
            "Present forbidden labels: 1",
        ),
    ],
)
def test_reports_genuine_regressions(
    tmp_path, capsys, primary, required, forbidden, detail, count
):
    source = tmp_path / "archive.sqlite"
    (digest,) = _archive(source, (URL, MONTHLY))
    fixture = _fixture(
        tmp_path / "review.csv", _review(URL, digest, primary, required, forbidden)
    )
    assert _run(source, fixture) == 1
    output = capsys.readouterr().out
    assert f"{detail} {URL} [{digest}]" in output
    assert count in output
    assert "Reviewed coverage: 1/1" in output


def test_reviews_historical_digest_and_reports_unreviewed_new_version(tmp_path, capsys):
    source = tmp_path / "archive.sqlite"
    old, new = _archive(source, (URL, MONTHLY), (URL, TARGETED))
    fixture = _fixture(tmp_path / "review.csv", _review(URL, old))
    assert _run(source, fixture, "--strict") == 0
    output = capsys.readouterr().out
    assert "Primary matches: 1" in output
    assert f"UNREVIEWED {URL} [{new}] (targeted_promotion)" in output
    assert "Unreviewed content versions: 1" in output


@pytest.mark.parametrize(("strict", "code"), [(False, 0), (True, 2)])
def test_partial_coverage_requires_exact_digest(tmp_path, capsys, strict, code):
    source = tmp_path / "archive.sqlite"
    reviewed, unreviewed = _archive(source, (URL, MONTHLY), (OTHER_URL, TARGETED))
    missing = "0" * 64
    fixture = _fixture(
        tmp_path / "review.csv", _review(URL, reviewed), _review(OTHER_URL, missing)
    )
    assert _run(source, fixture, *(["--strict"] if strict else [])) == code
    output = capsys.readouterr().out
    assert f"UNAVAILABLE {OTHER_URL} [{missing}] (version absent)" in output
    assert f"UNREVIEWED {OTHER_URL} [{unreviewed}]" in output
    assert "Reviewed coverage: 1/2" in output
    assert "Primary mismatches: 0" in output
    assert "Unavailable reviewed versions: 1" in output
    assert ("Strict coverage failed." if strict else "Partial coverage.") in output


@pytest.mark.parametrize(
    ("raw", "reason"), [(None, "missing"), (b"bad gzip", "corrupt")]
)
def test_unverified_reviewed_version_is_unavailable(tmp_path, capsys, raw, reason):
    source = tmp_path / "archive.sqlite"
    (digest,) = _archive(source, (URL, MONTHLY))
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("UPDATE versions SET raw_gzip=?", (raw,))
    fixture = _fixture(tmp_path / "review.csv", _review(URL, digest))
    assert _run(source, fixture) == 2
    output = capsys.readouterr().out
    assert f"UNAVAILABLE {URL} [{digest}] ({reason} evidence)" in output
    assert "Reviewed coverage: 0/1" in output
    assert "Primary mismatches: 0" in output
    assert "No reviewed content versions could be verified." in output


@pytest.mark.parametrize(
    ("rows", "error"),
    [
        ((), "no reviewed versions"),
        (
            (_review(URL, "0" * 64), _review(URL, "0" * 64)),
            "duplicate URL and content digest",
        ),
        ((_review(URL + "?tracking=1", "0" * 64),), "canonical Gigaclear URL"),
        ((_review(URL, "0" * 63),), "SHA-256 content digest"),
        ((_review(URL, "0" * 64, "Monthly Campaign"),), "invalid primary category"),
        (
            (_review(URL, "0" * 64, required="gift_card gift_card"),),
            "invalid or duplicate secondary label",
        ),
        (
            (_review(URL, "0" * 64, required="gift_card", forbidden="gift_card"),),
            "both required and forbidden",
        ),
        (
            ((URL, "0" * 64, "monthly_campaign", "", "", "", ""),),
            "invalid baseline ruleset",
        ),
        (((URL, "0" * 64),), "wrong number of fields"),
    ],
)
def test_invalid_fixture_entries_fail_before_opening_archive(
    tmp_path, capsys, rows, error
):
    fixture = _fixture(tmp_path / "review.csv", *rows)
    assert _run(tmp_path / "missing.sqlite", fixture) == 2
    assert error in capsys.readouterr().err
