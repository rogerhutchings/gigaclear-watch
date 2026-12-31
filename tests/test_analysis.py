import gzip
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from gigaclear_watch import archive, parsing
from gigaclear_watch.analysis.cli import main
from gigaclear_watch.analysis.database import APPLICATION_ID, connect_read_only
from gigaclear_watch.analysis.runner import (
    AnalysisError,
    analysis_summary,
    rebuild_analysis,
)

URL = "https://www.gigaclear.com/residential-terms-conditions/july"


def page(text="Terms " * 24, link="one"):
    return (
        f'<title>Gigaclear July</title><main>{text}<a href="/{link}">Details</a></main>'
    ).encode()


def make_current_archive(path, bodies=None, urls=None):
    bodies = bodies or [page()]
    urls = urls or [URL] * len(bodies)
    with closing(sqlite3.connect(path)) as db:
        archive.initialise(db)
        for url, body in zip(urls, bodies, strict=True):
            archive.check(db, url, "index", lambda _, body=body: body, discover=True)


def make_legacy_archive(path, body=None):
    body = body or page()
    title = "Gigaclear July"
    text = "\n".join(" ".join(line.split()) for line in ("Terms " * 24, "Details"))
    digest = hashlib.sha256((title + "\n" + text).encode()).hexdigest()
    raw_sha256 = hashlib.sha256(body).hexdigest()
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            """
            CREATE TABLE versions(
                url TEXT,digest TEXT,captured TEXT,title TEXT,content TEXT,
                raw_sha256 TEXT,raw_gzip BLOB,PRIMARY KEY(url,digest)
            );
            CREATE TABLE checks(
                id INTEGER PRIMARY KEY,checked TEXT,url TEXT,source TEXT,
                status TEXT,digest TEXT,error TEXT
            );
            """
        )
        db.execute(
            "INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
            (
                URL,
                digest,
                "2026-12-01T12:00:00+00:00",
                title,
                text,
                raw_sha256,
                gzip.compress(body),
            ),
        )
        db.execute(
            "INSERT INTO checks VALUES(1,?,?,?,?,?,NULL)",
            ("2026-12-01T12:00:00+00:00", URL, "index", "new", digest),
        )
        db.commit()
    return digest


def logical_rows(path):
    with closing(connect_read_only(path)) as db:
        rows = {}
        for table in (
            "documents",
            "document_versions",
            "structural_snapshots",
            "evidence",
            "evidence_observations",
            "classifications",
            "classification_evidence",
            "classification_review_issues",
            "review_issues",
        ):
            rows[table] = db.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall()
        return rows


def test_current_archive_rebuild_and_deterministic_logical_results(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_current_archive(source)

    first = rebuild_analysis(source, output)
    first_rows = logical_rows(output)
    second = rebuild_analysis(source, output)

    assert first["source_archive_id"] == second["source_archive_id"]
    assert first_rows == logical_rows(output)
    assert first["content_versions"] == 1
    assert first["structural_snapshots"] == 1
    assert first["verified_evidence"] == 2
    assert first["distinct_response_bodies"] == 1
    assert first["review_issues"] == 0
    with closing(connect_read_only(output)) as db:
        assert db.execute("PRAGMA application_id").fetchone() == (APPLICATION_ID,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_legacy_archive_without_structural_tables(tmp_path):
    source = tmp_path / "legacy.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)

    stats = rebuild_analysis(source, output)

    assert stats["source_urls"] == 1
    assert stats["content_versions"] == 1
    assert stats["structural_snapshots"] == 0
    assert stats["verified_evidence"] == 1
    assert stats["review_issues"] == 0


def test_versions_and_snapshots_keep_archive_relationships_without_cross_product(
    tmp_path,
):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    # Content digest ignores anchor destinations while the structural fingerprint
    # retains them. One content version therefore has two observed structures.
    make_current_archive(source, [page(link="alpha"), page(link="beta")])

    stats = rebuild_analysis(source, output)

    assert stats["content_versions"] == 1
    assert stats["structural_snapshots"] == 2
    with closing(connect_read_only(output)) as db:
        assert db.execute("SELECT COUNT(*) FROM document_versions").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM structural_snapshots").fetchone() == (
            2,
        )
        assert db.execute("SELECT COUNT(*) FROM evidence_observations").fetchone() == (
            4,
        )
        assert db.execute(
            "SELECT COUNT(*) FROM evidence WHERE kind='content_version'"
        ).fetchone() == (1,)


def test_reversions_keep_observations_on_the_original_version(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    body_a = page("Terms " * 24 + "First", "alpha")
    body_b = page("Terms " * 24 + "Second", "beta")
    make_current_archive(source, [body_a, body_b, body_a])

    stats = rebuild_analysis(source, output)

    assert stats["content_versions"] == 2
    assert stats["structural_snapshots"] == 2
    with closing(connect_read_only(output)) as db:
        digest_a = (
            sqlite3.connect(source)
            .execute(
                "SELECT digest FROM versions WHERE raw_sha256=? LIMIT 1",
                (hashlib.sha256(body_a).hexdigest(),),
            )
            .fetchone()[0]
        )
        evidence_key = db.execute(
            """
            SELECT evidence_key FROM document_versions
            WHERE document_key=(SELECT document_key FROM documents WHERE url=?)
            AND content_digest=?
            """,
            (URL, digest_a),
        ).fetchone()[0]
        observations = db.execute(
            "SELECT observation_id FROM evidence_observations WHERE evidence_key=? ORDER BY observation_id",
            (evidence_key,),
        ).fetchall()
        assert len(observations) == 2


def test_identical_response_bodies_across_urls_are_counted_once(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    body = page()
    with closing(sqlite3.connect(source)) as db:
        archive.initialise(db)
        for url in (URL, URL + "-other"):
            archive.check(db, url, "index", lambda _, body=body: body, discover=True)

    stats = rebuild_analysis(source, output)

    assert stats["content_versions"] == 2
    assert stats["source_urls"] == 2
    assert stats["distinct_response_bodies"] == 1
    assert stats["verified_evidence"] == 4
    with closing(connect_read_only(output)) as db:
        assert db.execute(
            "SELECT COUNT(DISTINCT document_key) FROM documents"
        ).fetchone() == (2,)
        assert db.execute(
            "SELECT COUNT(DISTINCT evidence_key) FROM evidence"
        ).fetchone() == (4,)


def test_missing_and_corrupt_evidence_are_published_as_issues(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE versions SET raw_gzip=NULL")
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["missing_evidence"] == 1
    assert stats["corrupt_evidence"] == 0
    assert stats["review_issues"] == 1
    with closing(connect_read_only(output)) as db:
        issue = db.execute("SELECT issue_type,detail FROM review_issues").fetchone()
        assert issue[0] == "missing_evidence"
        assert "No retained response body" in issue[1]

    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE versions SET raw_gzip=x'010203'")
        db.commit()
    stats = rebuild_analysis(source, output)
    assert stats["missing_evidence"] == 0
    assert stats["corrupt_evidence"] == 1
    assert stats["review_issues"] == 1


def test_source_observation_without_retained_version_is_a_review_issue(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute(
            "INSERT INTO checks(url,source,status,digest) VALUES(?,?,?,?)",
            (URL, "index", "changed", "missing-digest"),
        )
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["review_issues"] == 1
    with closing(connect_read_only(output)) as db:
        assert db.execute("SELECT issue_type FROM review_issues").fetchone() == (
            "observation_without_retained_content_version",
        )


def test_empty_valid_archive_is_supported_and_missing_archive_fails(tmp_path):
    source = tmp_path / "empty.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    with closing(sqlite3.connect(source)) as db:
        db.executescript(
            "CREATE TABLE versions(url,digest,captured,raw_sha256,raw_gzip);"
            "CREATE TABLE checks(id,url,checked,digest);"
        )
    stats = rebuild_analysis(source, output)
    assert stats["source_urls"] == 0
    assert stats["verified_evidence"] == 0
    with pytest.raises(FileNotFoundError):
        rebuild_analysis(tmp_path / "absent.sqlite3", tmp_path / "other.sqlite3")


def test_invalid_source_and_failed_rebuild_preserve_previous_output(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    rebuild_analysis(source, output)
    before = output.read_bytes()
    invalid = tmp_path / "invalid.sqlite3"
    with closing(sqlite3.connect(invalid)) as db:
        db.execute("CREATE TABLE unrelated(value)")

    with pytest.raises(AnalysisError, match="missing required tables"):
        rebuild_analysis(invalid, output)

    assert output.read_bytes() == before


def test_unrelated_existing_sqlite_database_is_not_overwritten(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "unrelated.sqlite3"
    make_legacy_archive(source)
    with closing(sqlite3.connect(output)) as db:
        db.execute("CREATE TABLE personal_data(value)")
        db.execute("INSERT INTO personal_data VALUES('keep')")
    before = output.read_bytes()

    with pytest.raises(AnalysisError, match="Refusing to overwrite"):
        rebuild_analysis(source, output)

    assert output.read_bytes() == before


def test_source_destination_collisions_and_symlink_aliases_are_rejected(tmp_path):
    source = tmp_path / "archive.sqlite3"
    make_legacy_archive(source)
    with pytest.raises(AnalysisError, match="must be different"):
        rebuild_analysis(source, source)
    alias = tmp_path / "archive-alias.sqlite3"
    alias.symlink_to(source)
    with pytest.raises(AnalysisError, match="must be different"):
        rebuild_analysis(source, alias)
    hardlink = tmp_path / "archive-hardlink.sqlite3"
    hardlink.hardlink_to(source)
    with pytest.raises(AnalysisError, match="must be different"):
        rebuild_analysis(source, hardlink)


def test_analysis_output_symlink_to_archive_is_not_modified(tmp_path):
    source = tmp_path / "archive.sqlite3"
    alias = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    alias.symlink_to(source)
    before = source.read_bytes()

    with pytest.raises(AnalysisError, match="must be different"):
        rebuild_analysis(source, alias)

    assert source.read_bytes() == before
    assert alias.is_symlink()


def test_read_only_summary_does_not_change_analysis_database(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    rebuild_analysis(source, output)
    before = hashlib.sha256(output.read_bytes()).hexdigest()

    stats = analysis_summary(output)

    assert stats["content_versions"] == 1
    assert hashlib.sha256(output.read_bytes()).hexdigest() == before


def test_cli_run_and_summary_exit_codes(tmp_path, capsys):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)

    assert main(["--archive", str(source), "--output", str(output)]) == 0
    assert "Retained content versions: 1" in capsys.readouterr().out
    assert main(["--output", str(output), "--summary"]) == 0
    assert "Review issues: 0" in capsys.readouterr().out


def test_incomplete_cli_run_publishes_and_returns_two(tmp_path, capsys):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE versions SET raw_gzip=NULL")
        db.commit()

    assert main(["--archive", str(source), "--output", str(output)]) == 2
    assert "Missing evidence records: 1" in capsys.readouterr().out
    assert output.is_file()


def test_analysis_schema_has_expected_foreign_key_relationships(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_current_archive(source)
    rebuild_analysis(source, output)

    with closing(connect_read_only(output)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"
            )
        } >= {
            "analysis_runs",
            "documents",
            "document_versions",
            "structural_snapshots",
            "classifications",
            "evidence",
            "review_issues",
        }


def test_supplemental_structural_body_stays_distinct_from_content_evidence(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    body = page()
    make_current_archive(source, [body])
    supplemental = page("Terms " * 24 + "A structure only body", "other")
    with closing(sqlite3.connect(source)) as db:
        row = db.execute(
            "SELECT url,fingerprint_version,fingerprint,captured,raw_sha256 FROM structural_snapshots"
        ).fetchone()
        url, version, _, _, _ = row
        fingerprint = parsing.parsed_response(url, supplemental)[3]
        raw_sha256 = hashlib.sha256(supplemental).hexdigest()
        db.execute(
            "INSERT INTO structural_snapshots(url,fingerprint_version,fingerprint,captured,raw_sha256,raw_gzip,version_digest) VALUES(?,?,?,?,?,?,NULL)",
            (
                url,
                version,
                fingerprint,
                "2026-12-02T00:00:00+00:00",
                raw_sha256,
                gzip.compress(supplemental),
            ),
        )
        supplemental_id = db.execute(
            "SELECT MAX(id) FROM structural_snapshots"
        ).fetchone()[0]
        cursor = db.execute(
            "INSERT INTO checks(checked,url,source,status,digest) "
            "SELECT checked,url,source,status,digest FROM checks WHERE url=? ORDER BY id LIMIT 1",
            (url,),
        )
        db.execute(
            "INSERT INTO structural_checks(check_id,snapshot_id,changed) VALUES(?,?,0)",
            (cursor.lastrowid, supplemental_id),
        )
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["content_versions"] == 1
    assert stats["structural_snapshots"] == 2
    assert stats["distinct_response_bodies"] == 2
    with closing(connect_read_only(output)) as db:
        snapshot = db.execute(
            "SELECT version_digest FROM structural_snapshots WHERE fingerprint=?",
            (fingerprint,),
        ).fetchone()
        assert snapshot == (None,)


def _identity_rows(path):
    with closing(connect_read_only(path)) as db:
        documents = dict(db.execute("SELECT url,document_key FROM documents"))
        evidence = {row[0] for row in db.execute("SELECT evidence_key FROM evidence")}
        state_id = db.execute("SELECT source_archive_id FROM analysis_runs").fetchone()[
            0
        ]
        return documents, evidence, state_id


def test_distinct_archive_states_keep_stable_evidence_namespaces(tmp_path):
    first_archive = tmp_path / "first.sqlite3"
    changed_archive = tmp_path / "changed.sqlite3"
    make_legacy_archive(first_archive)
    make_legacy_archive(changed_archive)
    with closing(sqlite3.connect(changed_archive)) as db:
        digest = db.execute("SELECT digest FROM versions").fetchone()[0]
        db.execute(
            "INSERT INTO checks(checked,url,source,status,digest) VALUES(?,?,?,?,?)",
            ("2026-12-02T12:00:00+00:00", URL, "index", "unchanged", digest),
        )
        db.commit()
    first_output = tmp_path / "first-analysis.sqlite3"
    changed_output = tmp_path / "changed-analysis.sqlite3"

    first = rebuild_analysis(first_archive, first_output)
    changed = rebuild_analysis(changed_archive, changed_output)
    first_documents, first_evidence, first_state = _identity_rows(first_output)
    changed_documents, changed_evidence, changed_state = _identity_rows(changed_output)

    assert first_state == first["source_archive_id"]
    assert changed_state == changed["source_archive_id"]
    assert first_state != changed_state
    assert first_documents == changed_documents
    assert first_evidence == changed_evidence
    assert first["source_urls"] == changed["source_urls"] == 1


def test_evidence_identity_survives_archive_growth_and_new_records(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    original_body = page()
    make_current_archive(source, [original_body])
    first = rebuild_analysis(source, output)
    documents, evidence, state_id = _identity_rows(output)

    with closing(sqlite3.connect(source)) as db:
        archive.check(db, URL, "index", lambda _: original_body, discover=True)
    unchanged = rebuild_analysis(source, output)
    new_documents, new_evidence, new_state = _identity_rows(output)
    assert new_state != state_id
    assert documents.items() <= new_documents.items()
    assert evidence <= new_evidence

    other_url = URL + "-other"
    with closing(sqlite3.connect(source)) as db:
        archive.check(db, other_url, "index", lambda _: original_body, discover=True)
    unrelated = rebuild_analysis(source, output)
    other_documents, other_evidence, other_state = _identity_rows(output)
    assert other_state != new_state
    assert other_documents[URL] == documents[URL]
    assert evidence <= other_evidence
    assert other_url in other_documents

    new_version_body = page("Terms " * 24 + "Renewed", "one")
    with closing(sqlite3.connect(source)) as db:
        archive.check(db, URL, "index", lambda _: new_version_body, discover=True)
    new_version = rebuild_analysis(source, output)
    version_documents, version_evidence, version_state = _identity_rows(output)
    assert version_state != other_state
    assert version_documents[URL] == documents[URL]
    assert other_evidence <= version_evidence
    assert new_version["content_versions"] > unrelated["content_versions"]

    structural_only_body = page(link="changed-link")
    with closing(sqlite3.connect(source)) as db:
        archive.check(db, URL, "index", lambda _: structural_only_body, discover=True)
    structural = rebuild_analysis(source, output)
    structural_documents, structural_evidence, structural_state = _identity_rows(output)
    assert structural_state != version_state
    assert structural_documents[URL] == documents[URL]
    assert version_evidence <= structural_evidence
    assert structural["structural_snapshots"] > new_version["structural_snapshots"]
    assert first["source_archive_id"] != unchanged["source_archive_id"]


def test_identical_evidence_in_separately_created_archives_has_same_keys(tmp_path):
    body = page()
    paths = (tmp_path / "one.sqlite3", tmp_path / "two.sqlite3")
    outputs = (tmp_path / "one-analysis.sqlite3", tmp_path / "two-analysis.sqlite3")
    for path in paths:
        make_current_archive(path, [body])
    with closing(sqlite3.connect(paths[1])) as db:
        digest = db.execute("SELECT digest FROM versions").fetchone()[0]
        db.execute(
            "INSERT INTO checks(checked,url,source,status,digest) VALUES(?,?,?,?,?)",
            ("2026-12-02T12:00:00+00:00", URL, "index", "unchanged", digest),
        )
        db.commit()
    first = rebuild_analysis(paths[0], outputs[0])
    second = rebuild_analysis(paths[1], outputs[1])
    first_documents, first_evidence, _ = _identity_rows(outputs[0])
    second_documents, second_evidence, _ = _identity_rows(outputs[1])

    assert first["source_archive_id"] != second["source_archive_id"]
    assert first_documents == second_documents
    assert first_evidence == second_evidence


def test_same_normalized_content_and_fingerprint_keep_distinct_raw_body_ids(
    tmp_path,
):
    first_body = page()
    split_text_body = b"<!-- retained formatting -->" + first_body
    first_archive = tmp_path / "first.sqlite3"
    second_archive = tmp_path / "second.sqlite3"
    first_output = tmp_path / "first-analysis.sqlite3"
    second_output = tmp_path / "second-analysis.sqlite3"
    make_current_archive(first_archive, [first_body])
    make_current_archive(second_archive, [split_text_body])

    rebuild_analysis(first_archive, first_output)
    rebuild_analysis(second_archive, second_output)
    first_documents, _, _ = _identity_rows(first_output)
    second_documents, _, _ = _identity_rows(second_output)

    with (
        closing(connect_read_only(first_output)) as first_db,
        closing(connect_read_only(second_output)) as second_db,
    ):
        first_rows = {
            row[0]: (row[1], row[2])
            for row in first_db.execute(
                "SELECT kind,evidence_key,raw_sha256 FROM evidence"
            )
        }
        second_rows = {
            row[0]: (row[1], row[2])
            for row in second_db.execute(
                "SELECT kind,evidence_key,raw_sha256 FROM evidence"
            )
        }
        assert (
            first_db.execute("SELECT content_digest FROM document_versions").fetchone()
            == second_db.execute(
                "SELECT content_digest FROM document_versions"
            ).fetchone()
        )
        assert (
            first_db.execute("SELECT fingerprint FROM structural_snapshots").fetchone()
            == second_db.execute(
                "SELECT fingerprint FROM structural_snapshots"
            ).fetchone()
        )

    assert first_documents == second_documents
    assert first_rows["content_version"][0] != second_rows["content_version"][0]
    assert first_rows["structural_snapshot"][0] != second_rows["structural_snapshot"][0]
    assert first_rows["content_version"][1] != second_rows["content_version"][1]
    assert first_rows["structural_snapshot"][1] != second_rows["structural_snapshot"][1]


def test_destination_sidecar_blocks_publish_and_preserves_previous_database(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    rebuild_analysis(source, output)
    before = output.read_bytes()
    sidecar = Path(str(output) + "-wal")
    sidecar.write_bytes(b"active")

    with pytest.raises(AnalysisError, match="active SQLite sidecars"):
        rebuild_analysis(source, output)

    assert output.read_bytes() == before
    assert sidecar.read_bytes() == b"active"
    sidecar.unlink()


def test_source_archive_hash_is_unchanged_by_analysis(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_current_archive(source)
    before = hashlib.sha256(source.read_bytes()).hexdigest()

    rebuild_analysis(source, output)

    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_summary_of_missing_analysis_is_a_cli_error(tmp_path, capsys):
    assert main(["--summary", "--output", str(tmp_path / "missing.sqlite3")]) == 1
    assert "Analysis failed" in capsys.readouterr().err


def test_corrupt_structural_snapshot_is_reported_without_losing_content_evidence(
    tmp_path,
):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_current_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute(
            "UPDATE structural_snapshots SET raw_gzip=x'010203',version_digest=NULL"
        )
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["verified_evidence"] == 1
    assert stats["corrupt_evidence"] == 1
    assert stats["review_issues"] == 1
    with closing(connect_read_only(output)) as db:
        statuses = db.execute(
            "SELECT kind,verification_status FROM evidence ORDER BY kind"
        ).fetchall()
        assert statuses == [
            ("content_version", "verified"),
            ("structural_snapshot", "corrupt"),
        ]


def _two_document_archive(path):
    urls = (URL, URL + "-other")
    bodies = (page("Terms " * 24 + "First", "a"), page("Terms " * 24 + "Second", "b"))
    make_current_archive(path, bodies, urls)
    with closing(sqlite3.connect(path)) as db:
        links = db.execute(
            "SELECT c.id,sc.snapshot_id,s.url FROM checks c "
            "JOIN structural_checks sc ON sc.check_id=c.id "
            "JOIN structural_snapshots s ON s.id=sc.snapshot_id ORDER BY c.id"
        ).fetchall()
    return links


def test_cross_url_structural_observation_is_reported_without_dropping_valid_link(
    tmp_path,
):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    (check_a, snapshot_a, _), (check_b, snapshot_b, _) = _two_document_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute(
            "UPDATE structural_checks SET snapshot_id=? WHERE check_id=?",
            (snapshot_b, check_a),
        )
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["review_issues"] == 1
    with closing(connect_read_only(output)) as db:
        assert db.execute("SELECT issue_type FROM review_issues").fetchone() == (
            "structural_observation_url_mismatch",
        )
        observations = db.execute(
            """SELECT observation_id FROM evidence_observations
                WHERE relationship='structural_snapshot_observation' ORDER BY observation_id"""
        ).fetchall()
        assert observations == [(check_b,)]
        assert db.execute("SELECT COUNT(*) FROM structural_snapshots").fetchone() == (
            2,
        )
    assert snapshot_a != snapshot_b


def test_missing_structural_check_is_reported_and_valid_other_document_survives(
    tmp_path,
):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    (check_a, _, _), (check_b, _, _) = _two_document_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute("DELETE FROM checks WHERE id=?", (check_a,))
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["review_issues"] == 1
    with closing(connect_read_only(output)) as db:
        assert db.execute("SELECT issue_type FROM review_issues").fetchone() == (
            "structural_observation_missing_check",
        )
        assert db.execute(
            """SELECT observation_id FROM evidence_observations
                WHERE relationship='structural_snapshot_observation'"""
        ).fetchall() == [(check_b,)]


def test_missing_structural_snapshot_is_reported_and_valid_other_survives(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    (_, snapshot_a, _), (check_b, snapshot_b, _) = _two_document_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute("DELETE FROM structural_snapshots WHERE id=?", (snapshot_a,))
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["review_issues"] == 1
    with closing(connect_read_only(output)) as db:
        assert db.execute("SELECT issue_type FROM review_issues").fetchone() == (
            "structural_observation_missing_snapshot",
        )
        assert db.execute(
            """SELECT observation_id FROM evidence_observations
                WHERE relationship='structural_snapshot_observation'"""
        ).fetchall() == [(check_b,)]
        assert db.execute("SELECT COUNT(*) FROM structural_snapshots").fetchone() == (
            1,
        )
    assert snapshot_a != snapshot_b


def test_failed_observation_cannot_be_published_as_structural_support(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    (check_a, _, _), (check_b, _, _) = _two_document_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute(
            "UPDATE checks SET status='error',digest=NULL WHERE id=?", (check_a,)
        )
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["review_issues"] == 1
    with closing(connect_read_only(output)) as db:
        assert db.execute("SELECT issue_type FROM review_issues").fetchone() == (
            "structural_observation_unsuccessful_check",
        )
        assert db.execute(
            """SELECT observation_id FROM evidence_observations
                WHERE relationship='structural_snapshot_observation'"""
        ).fetchall() == [(check_b,)]


def test_distinct_content_digests_can_share_one_structural_snapshot(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    plain = page("Terms " * 24 + " More", "same")
    split_text = (
        f"<title>Gigaclear July</title><main>{'Terms ' * 24}"
        '<span>More</span><a href="/same">Details</a></main>'
    ).encode()
    assert (
        parsing.parse_document(URL, plain)[1]
        != parsing.parse_document(URL, split_text)[1]
    )
    assert (
        parsing.parsed_response(URL, plain)[3]
        == parsing.parsed_response(URL, split_text)[3]
    )
    make_current_archive(source, [plain, split_text])

    stats = rebuild_analysis(source, output)

    assert stats["content_versions"] == 2
    assert stats["structural_snapshots"] == 1
    assert stats["review_issues"] == 0
    with closing(connect_read_only(output)) as db:
        assert db.execute(
            """SELECT COUNT(*) FROM evidence_observations
                WHERE relationship='structural_snapshot_observation'"""
        ).fetchone() == (2,)
        assert db.execute(
            "SELECT COUNT(DISTINCT content_digest) FROM evidence WHERE kind='content_version'"
        ).fetchone() == (2,)


def test_malformed_identity_metadata_is_unverified_and_deterministic(tmp_path):
    sources = (tmp_path / "first.sqlite3", tmp_path / "second.sqlite3")
    outputs = (
        tmp_path / "first-analysis.sqlite3",
        tmp_path / "second-analysis.sqlite3",
    )
    first_body = page()
    second_body = b"<!-- different raw evidence -->" + first_body
    make_legacy_archive(sources[0], first_body)
    make_legacy_archive(sources[1], second_body)
    for source in sources:
        with closing(sqlite3.connect(source)) as db:
            db.execute("UPDATE versions SET raw_sha256=NULL")
            db.commit()

    stats = [
        rebuild_analysis(source, output)
        for source, output in zip(sources, outputs, strict=True)
    ]
    first_keys = _identity_rows(outputs[0])[1]
    rebuild_analysis(sources[0], outputs[0])

    assert all(item["verified_evidence"] == 0 for item in stats)
    assert all(item["corrupt_evidence"] == 1 for item in stats)
    assert all(item["review_issues"] == 1 for item in stats)
    assert first_keys == _identity_rows(outputs[0])[1]
    assert first_keys != _identity_rows(outputs[1])[1]
    with closing(connect_read_only(outputs[0])) as db:
        assert db.execute("SELECT verification_status FROM evidence").fetchone() == (
            "corrupt",
        )


def test_previous_analysis_schema_is_rebuilt_without_migration(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    with closing(sqlite3.connect(output)) as db:
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute("PRAGMA user_version=2")
        db.execute("CREATE TABLE analysis_runs(run_id TEXT PRIMARY KEY)")
        db.execute(
            "CREATE TABLE classifications(document_key TEXT NOT NULL, label TEXT NOT NULL)"
        )
        db.commit()
    stats = rebuild_analysis(source, output)

    assert stats["verified_evidence"] == 1
    with closing(connect_read_only(output)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT label FROM classifications").fetchone() == (
            "unknown",
        )


def test_well_formed_but_inconsistent_content_digest_is_corrupt(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    replacement_digest = "a" * 64
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE versions SET digest=?", (replacement_digest,))
        db.execute("UPDATE checks SET digest=?", (replacement_digest,))
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["verified_evidence"] == 0
    assert stats["corrupt_evidence"] == 1
    with closing(connect_read_only(output)) as db:
        assert (
            db.execute("SELECT verification_error FROM evidence")
            .fetchone()[0]
            .startswith("Content digest mismatch:")
        )


def test_well_formed_but_inconsistent_fingerprint_is_corrupt(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_current_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE structural_snapshots SET fingerprint=?", ("f" * 64,))
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["verified_evidence"] == 1
    assert stats["corrupt_evidence"] == 1
    with closing(connect_read_only(output)) as db:
        assert (
            db.execute(
                "SELECT verification_error FROM evidence WHERE kind='structural_snapshot'"
            )
            .fetchone()[0]
            .startswith("Structural fingerprint mismatch:")
        )


def test_source_url_metric_includes_version_without_observation(tmp_path):
    source = tmp_path / "archive.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    make_legacy_archive(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute("DELETE FROM checks")
        db.commit()

    stats = rebuild_analysis(source, output)

    assert stats["source_urls"] == 1
    assert stats["content_versions"] == 1
    with closing(connect_read_only(output)) as db:
        assert db.execute("SELECT COUNT(*) FROM evidence_observations").fetchone() == (
            0,
        )
