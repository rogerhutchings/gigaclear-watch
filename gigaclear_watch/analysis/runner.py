"""Rebuild a compact, reproducible index of verified archive evidence."""

import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import zlib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

from .. import parsing
from ..evidence import EvidenceError, read_content_version, read_structural_snapshot
from .database import APPLICATION_ID, SCHEMA

ANALYSIS_SCHEMA_VERSION = 2
ANALYSIS_IMPLEMENTATION_VERSION = "0.2.0"
DEFAULT_ARCHIVE = Path("data/archive.sqlite3")
DEFAULT_ANALYSIS = Path("data/analysis.sqlite3")


class AnalysisError(ValueError):
    """The archive or destination cannot be used safely for analysis."""


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _typed_value(value):
    if isinstance(value, bytes):
        return ["bytes", value.hex()]
    if value is None:
        return ["null", None]
    if isinstance(value, int):
        return ["integer", value]
    if isinstance(value, float):
        return ["real", value.hex()]
    return ["text", str(value)]


def _hash_field(digest, value: bytes):
    digest.update(len(value).to_bytes(8, "big"))
    digest.update(value)


def _source_state_sha256(db: sqlite3.Connection) -> str:
    """Hash the logical contents of the current SQLite read snapshot."""
    digest = hashlib.sha256()
    schema = db.execute(
        """
        SELECT type,name,tbl_name,sql FROM sqlite_schema
        WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name
        """
    ).fetchall()
    _hash_field(digest, json.dumps(schema, separators=(",", ":")).encode())
    tables = db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    for (table,) in tables:
        _hash_field(digest, table.encode())
        rows = [
            json.dumps([_typed_value(value) for value in row], separators=(",", ":"))
            for row in db.execute(f"SELECT * FROM {_quoted(table)}")
        ]
        digest.update(len(rows).to_bytes(8, "big"))
        for row in sorted(rows):
            _hash_field(digest, row.encode())
    for pragma in ("application_id", "user_version"):
        value = db.execute(f"PRAGMA {pragma}").fetchone()[0]
        _hash_field(digest, f"{pragma}:{value}".encode())
    return digest.hexdigest()


def _table_columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({_quoted(table)})")}


def _validate_archive(db: sqlite3.Connection) -> bool:
    tables = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    required = {"versions", "checks"}
    if not required.issubset(tables):
        raise AnalysisError(
            "Source archive is missing required tables: "
            + ", ".join(sorted(required - tables))
        )
    expected = {
        "versions": {"url", "digest", "captured", "raw_sha256", "raw_gzip"},
        "checks": {"id", "url", "checked", "digest"},
    }
    for table, columns in expected.items():
        absent = columns - _table_columns(db, table)
        if absent:
            raise AnalysisError(
                f"Source archive table {table} is missing columns: "
                + ", ".join(sorted(absent))
            )
    has_snapshots = "structural_snapshots" in tables
    has_structural_checks = "structural_checks" in tables
    if has_snapshots != has_structural_checks:
        raise AnalysisError(
            "Source archive has an incomplete structural snapshot schema"
        )
    if has_snapshots:
        expected["structural_snapshots"] = {
            "id",
            "url",
            "fingerprint_version",
            "fingerprint",
            "captured",
            "raw_sha256",
            "raw_gzip",
            "version_digest",
        }
        expected["structural_checks"] = {"check_id", "snapshot_id"}
        for table in ("structural_snapshots", "structural_checks"):
            absent = expected[table] - _table_columns(db, table)
            if absent:
                raise AnalysisError(
                    f"Source archive table {table} is missing columns: "
                    + ", ".join(sorted(absent))
                )
    return has_snapshots


def _identity_key(namespace: str, *parts) -> str:
    value = json.dumps(
        [namespace, *(_typed_value(part) for part in parts)],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"{namespace}:sha256:{hashlib.sha256(value.encode()).hexdigest()}"


def _raw_identity_fallback(source_db, kind, reader_key, captured, identity_row_id=None):
    if kind == "content_version":
        if identity_row_id is None:
            query, key = (
                "SELECT raw_gzip FROM versions WHERE url IS ? AND digest IS ?",
                reader_key,
            )
        else:
            query, key = (
                "SELECT raw_gzip FROM versions WHERE rowid=?",
                (identity_row_id,),
            )
    else:
        query = """
            SELECT COALESCE(s.raw_gzip,v.raw_gzip)
            FROM structural_snapshots s
            LEFT JOIN versions v ON v.url=s.url AND v.digest=s.version_digest
            WHERE s.id=?
            """
        key = reader_key
    row = source_db.execute(query, key).fetchone()
    if row is not None and row[0] is not None:
        if isinstance(row[0], bytes):
            try:
                return (
                    "body-sha256:" + hashlib.sha256(gzip.decompress(row[0])).hexdigest()
                )
            except (EOFError, OSError, TypeError, ValueError, zlib.error):
                return "stored-gzip-sha256:" + hashlib.sha256(row[0]).hexdigest()
        encoded = json.dumps(_typed_value(row[0]), separators=(",", ":"))
        return "stored-value-sha256:" + hashlib.sha256(encoded.encode()).hexdigest()
    return f"missing-body-at:{captured!r}"


def _analysis_run_id(state_sha256: str) -> str:
    return _identity_key(
        "gigaclear-watch/analysis-run/v1",
        "gigaclear-analysis-run",
        state_sha256,
        str(ANALYSIS_SCHEMA_VERSION),
        ANALYSIS_IMPLEMENTATION_VERSION,
    )


def _evidence_metadata_errors(
    url,
    kind,
    digest,
    fingerprint_version,
    fingerprint,
    raw_sha256,
    captured,
) -> list[str]:
    errors = []
    if not isinstance(url, str) or not url or url != url.strip():
        errors.append("source URL is missing or malformed")
    else:
        try:
            parts = urlsplit(url)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or any(char.isspace() or char == "\\" for char in parts.netloc)
            ):
                errors.append("source URL is not an absolute HTTP(S) URL")
            _ = parts.port
        except ValueError:
            errors.append("source URL is malformed")
    if (
        not isinstance(raw_sha256, str)
        or len(raw_sha256) != 64
        or any(char not in "0123456789abcdef" for char in raw_sha256)
    ):
        errors.append("raw SHA-256 is missing or malformed")
    if not isinstance(captured, str) or not captured:
        errors.append("source capture timestamp is missing")
    else:
        try:
            captured_at = datetime.fromisoformat(captured)
            if captured_at.tzinfo is None:
                errors.append("source capture timestamp has no timezone")
        except ValueError:
            errors.append("source capture timestamp is malformed")
    if kind == "content_version":
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
        ):
            errors.append("content digest is missing or malformed")
    else:
        if not isinstance(fingerprint_version, int) or fingerprint_version < 1:
            errors.append("fingerprint algorithm version is missing or malformed")
        if (
            not isinstance(fingerprint, str)
            or len(fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in fingerprint)
        ):
            errors.append("structural fingerprint is missing or malformed")
    return errors


def _add_issue(
    db,
    run_id,
    issue_type,
    detail,
    *,
    document_key=None,
    evidence_key=None,
    source_observation_id=None,
):
    issue_key = _identity_key(
        "gigaclear-watch/review-issue/v1",
        run_id,
        issue_type,
        document_key or "",
        evidence_key or "",
        str(source_observation_id or ""),
        detail,
    )
    db.execute(
        """
        INSERT INTO review_issues(
            issue_key,run_id,document_key,evidence_key,issue_type,severity,
            source_observation_id,detail
        ) VALUES(?,?,?,?,?,?,?,?)
        """,
        (
            issue_key,
            run_id,
            document_key,
            evidence_key,
            issue_type,
            "warning",
            source_observation_id,
            detail,
        ),
    )


def _insert_evidence(
    analysis_db,
    source_db,
    *,
    run_id,
    source_archive_id,
    url,
    kind,
    digest=None,
    fingerprint_version=None,
    fingerprint=None,
    version_digest=None,
    captured=None,
    raw_sha256=None,
    identity_row_id=None,
    reader,
    reader_key,
):
    document_key = _identity_key("gigaclear-watch/document/v1", url)
    raw_identity_fallback = _raw_identity_fallback(
        source_db, kind, reader_key, captured, identity_row_id
    )
    raw_identity = (
        raw_sha256,
        raw_identity_fallback,
    )
    identity = (
        ("gigaclear-watch/content-evidence/v1", url, digest, *raw_identity)
        if kind == "content_version"
        else (
            "gigaclear-watch/structural-evidence/v1",
            url,
            fingerprint_version,
            fingerprint,
            *raw_identity,
        )
    )
    evidence_key = _identity_key(*identity)
    metadata_errors = _evidence_metadata_errors(
        url,
        kind,
        digest,
        fingerprint_version,
        fingerprint,
        raw_sha256,
        captured,
    )
    if metadata_errors:
        status = "corrupt"
        message = "Malformed evidence identity or provenance metadata: " + "; ".join(
            metadata_errors
        )
    else:
        try:
            retained = reader(source_db, *reader_key)
        except EvidenceError as error:
            status = (
                "missing"
                if str(error).startswith("No retained response body")
                else "corrupt"
            )
            message = str(error)
        else:
            if retained is None:
                status = "missing"
                message = "Evidence record is absent"
            else:
                status = "verified"
                message = None
                try:
                    if kind == "content_version":
                        title, content, _, _ = parsing.parse_document(
                            url, retained.body
                        )
                        actual_digest = hashlib.sha256(
                            (title + "\n" + content).encode()
                        ).hexdigest()
                        if actual_digest != digest:
                            status = "corrupt"
                            message = (
                                "Content digest mismatch: expected "
                                f"{digest}, got {actual_digest}"
                            )
                    elif fingerprint_version == parsing.STRUCTURAL_VERSION:
                        actual_fingerprint = parsing.parsed_response(
                            url, retained.body
                        )[3]
                        if actual_fingerprint != fingerprint:
                            status = "corrupt"
                            message = (
                                "Structural fingerprint mismatch: expected "
                                f"{fingerprint}, got {actual_fingerprint}"
                            )
                except (ValueError, ElementTree.ParseError) as error:
                    status = "corrupt"
                    message = f"Evidence identity cannot be recomputed: {error}"
    analysis_db.execute(
        """
        INSERT INTO evidence(
            evidence_key,document_key,source_archive_id,kind,content_digest,fingerprint_version,
            fingerprint,raw_sha256,captured_at,verification_status,verification_error
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            evidence_key,
            document_key,
            source_archive_id,
            kind,
            digest if kind == "content_version" else None,
            fingerprint_version,
            fingerprint,
            raw_sha256,
            captured,
            status,
            message,
        ),
    )
    if kind == "content_version":
        analysis_db.execute(
            "INSERT INTO document_versions VALUES(?,?,?)",
            (document_key, digest, evidence_key),
        )
        observations = source_db.execute(
            """SELECT id,checked FROM checks WHERE url=? AND digest=?
                AND status IN ('new','changed','unchanged') ORDER BY id""",
            (url, digest),
        )
        relationship = "content_digest_observation"
    else:
        analysis_db.execute(
            "INSERT INTO structural_snapshots VALUES(?,?,?,?,?)",
            (
                document_key,
                fingerprint_version,
                fingerprint,
                evidence_key,
                version_digest,
            ),
        )
        observations = source_db.execute(
            """
            SELECT c.id,c.checked FROM structural_checks sc
            JOIN checks c ON c.id=sc.check_id
            JOIN structural_snapshots s ON s.id=sc.snapshot_id
            WHERE sc.snapshot_id=? AND c.url=s.url
                AND c.status IN ('new','changed','unchanged') AND c.digest IS NOT NULL
            ORDER BY sc.check_id
            """,
            (reader_key[0],),
        )
        relationship = "structural_snapshot_observation"
    for observation_id, observed_at in observations:
        if observation_id is not None:
            analysis_db.execute(
                "INSERT INTO evidence_observations VALUES(?,?,?,?,?)",
                (
                    source_archive_id,
                    evidence_key,
                    observation_id,
                    observed_at,
                    relationship,
                ),
            )
    if status != "verified":
        _add_issue(
            analysis_db,
            run_id,
            f"{status}_evidence",
            message,
            document_key=document_key,
            evidence_key=evidence_key,
        )
    return document_key, evidence_key, status


def _ensure_existing_output_is_analysis(path: Path) -> None:
    if not path.exists():
        return
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        has_runs = db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='analysis_runs'"
        ).fetchone()
    except sqlite3.Error as error:
        raise AnalysisError(
            f"Refusing to overwrite non-analysis output {path}: {error}"
        ) from error
    finally:
        if "db" in locals():
            db.close()
    if (
        app_id != APPLICATION_ID
        or not 1 <= version <= ANALYSIS_SCHEMA_VERSION
        or not has_runs
    ):
        raise AnalysisError(
            f"Refusing to overwrite an unrelated database or file: {path}"
        )


def _sidecar_paths(path: Path) -> tuple[Path, ...]:
    return tuple(Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))


def _same_file(left: Path, right: Path) -> bool:
    if left.resolve(strict=False) == right.resolve(strict=False):
        return True
    try:
        return left.exists() and right.exists() and os.path.samefile(left, right)
    except OSError:
        return False


def _write_analysis(source_path: Path, output_path: Path, started_clock: float):
    source_uri = f"{source_path.as_uri()}?mode=ro"
    source_db = sqlite3.connect(source_uri, uri=True)
    source_db.execute("PRAGMA query_only=ON")
    source_db.execute("BEGIN")
    temporary_path = None
    completed = False
    try:
        has_snapshots = _validate_archive(source_db)
        state_sha256 = _source_state_sha256(source_db)
        source_archive_id = f"sha256:{state_sha256}"
        run_id = _analysis_run_id(state_sha256)
        versions = source_db.execute(
            "SELECT rowid,url,digest,captured,raw_sha256 FROM versions ORDER BY url,digest,rowid"
        ).fetchall()
        snapshots = (
            source_db.execute(
                """
                SELECT url,id,fingerprint_version,fingerprint,captured,raw_sha256,version_digest
                FROM structural_snapshots ORDER BY url,fingerprint_version,fingerprint
                """
            ).fetchall()
            if has_snapshots
            else []
        )
        source_urls = {
            row[0]
            for row in source_db.execute("SELECT url FROM checks WHERE url IS NOT NULL")
        }
        source_urls.update(row[1] for row in versions if row[1] is not None)
        source_urls.update(row[0] for row in snapshots if row[0] is not None)
        source_documents = set(source_urls)
        source_documents.update(row[1] for row in versions)
        source_documents.update(row[0] for row in snapshots)
        documents = {
            url: _identity_key("gigaclear-watch/document/v1", url)
            for url in sorted(
                source_documents, key=lambda item: (item is None, str(item))
            )
        }
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent
        )
        os.close(fd)
        temporary_path = Path(temporary_name)
        analysis_db = sqlite3.connect(temporary_path)
        try:
            analysis_db.execute("PRAGMA journal_mode=DELETE")
            analysis_db.execute("PRAGMA foreign_keys=ON")
            analysis_db.executescript(SCHEMA)
            analysis_db.execute("BEGIN IMMEDIATE")
            started_at = datetime.now(UTC).isoformat()
            analysis_db.execute(
                """
                INSERT INTO analysis_runs(
                    run_id,source_archive_id,source_state_sha256,schema_version,
                    implementation_version,started_at,processing_ms,source_urls,
                    content_versions,structural_snapshots,distinct_response_bodies,
                    verified_evidence,missing_evidence,corrupt_evidence,review_issues
                ) VALUES(?,?,?,?,?,?,0,?,?,?,0,0,0,0,0)
                """,
                (
                    run_id,
                    source_archive_id,
                    state_sha256,
                    ANALYSIS_SCHEMA_VERSION,
                    ANALYSIS_IMPLEMENTATION_VERSION,
                    started_at,
                    len(source_urls),
                    len(versions),
                    len(snapshots),
                ),
            )
            for url, document_key in documents.items():
                analysis_db.execute(
                    "INSERT INTO documents VALUES(?,?,?,?)",
                    (document_key, run_id, source_archive_id, url),
                )
            verified_raw_hashes = set()
            verified_count = missing_count = corrupt_count = 0
            for source_row_id, url, digest, captured, raw_sha256 in versions:
                _document_key, _evidence_key, status = _insert_evidence(
                    analysis_db,
                    source_db,
                    run_id=run_id,
                    source_archive_id=source_archive_id,
                    url=url,
                    kind="content_version",
                    digest=digest,
                    captured=captured,
                    raw_sha256=raw_sha256,
                    identity_row_id=source_row_id,
                    reader=read_content_version,
                    reader_key=(url, digest),
                )
                if status == "verified":
                    verified_count += 1
                    verified_raw_hashes.add(raw_sha256)
                elif status == "missing":
                    missing_count += 1
                else:
                    corrupt_count += 1
            snapshot_evidence_by_id = {}
            for (
                url,
                snapshot_id,
                version,
                fingerprint,
                captured,
                raw_sha256,
                version_digest,
            ) in snapshots:
                _document_key, _evidence_key, status = _insert_evidence(
                    analysis_db,
                    source_db,
                    run_id=run_id,
                    source_archive_id=source_archive_id,
                    url=url,
                    kind="structural_snapshot",
                    fingerprint_version=version,
                    fingerprint=fingerprint,
                    version_digest=version_digest,
                    captured=captured,
                    raw_sha256=raw_sha256,
                    reader=read_structural_snapshot,
                    reader_key=(snapshot_id,),
                )
                if status == "verified":
                    verified_count += 1
                    verified_raw_hashes.add(raw_sha256)
                elif status == "missing":
                    missing_count += 1
                else:
                    corrupt_count += 1
                snapshot_evidence_by_id[snapshot_id] = (
                    _evidence_key,
                    url,
                )
            for observation_id, url, digest in source_db.execute(
                """
                SELECT c.id,c.url,c.digest FROM checks c
                LEFT JOIN versions v ON v.url=c.url AND v.digest=c.digest
                WHERE c.digest IS NOT NULL AND v.url IS NULL ORDER BY c.id
                """
            ):
                _add_issue(
                    analysis_db,
                    run_id,
                    "observation_without_retained_content_version",
                    f"Observation {observation_id} references content digest {digest} without a retained version body.",
                    document_key=documents.get(url),
                    source_observation_id=observation_id,
                )
            if has_snapshots:
                for (
                    observation_id,
                    snapshot_id,
                    check_id,
                    check_url,
                    check_status,
                    check_digest,
                    retained_snapshot_id,
                    snapshot_url,
                ) in source_db.execute(
                    """
                    SELECT sc.check_id,sc.snapshot_id,c.id,c.url,c.status,c.digest,
                        s.id,s.url FROM structural_checks sc
                    LEFT JOIN checks c ON c.id=sc.check_id
                    LEFT JOIN structural_snapshots s ON s.id=sc.snapshot_id
                    ORDER BY sc.check_id,sc.snapshot_id
                    """
                ):
                    snapshot_evidence = snapshot_evidence_by_id.get(snapshot_id)
                    if check_id is None:
                        _add_issue(
                            analysis_db,
                            run_id,
                            "structural_observation_missing_check",
                            f"Structural observation {observation_id} has no source check.",
                            document_key=documents.get(snapshot_url),
                            evidence_key=snapshot_evidence[0]
                            if snapshot_evidence
                            else None,
                            source_observation_id=observation_id,
                        )
                    if retained_snapshot_id is None:
                        _add_issue(
                            analysis_db,
                            run_id,
                            "structural_observation_missing_snapshot",
                            f"Structural observation {observation_id} references missing snapshot {snapshot_id}.",
                            document_key=documents.get(check_url),
                            source_observation_id=observation_id,
                        )
                    if check_id is None or retained_snapshot_id is None:
                        continue
                    if (
                        not isinstance(check_url, str)
                        or not check_url
                        or check_url != snapshot_url
                    ):
                        _add_issue(
                            analysis_db,
                            run_id,
                            "structural_observation_url_mismatch",
                            f"Structural observation {observation_id} links check URL {check_url!r} to snapshot URL {snapshot_url!r}.",
                            document_key=documents.get(check_url),
                            evidence_key=snapshot_evidence[0]
                            if snapshot_evidence
                            else None,
                            source_observation_id=observation_id,
                        )
                    if check_status not in {"new", "changed", "unchanged"} or (
                        check_digest is None
                    ):
                        _add_issue(
                            analysis_db,
                            run_id,
                            "structural_observation_unsuccessful_check",
                            f"Structural observation {observation_id} is linked to unsuccessful check status {check_status!r}.",
                            document_key=documents.get(check_url),
                            evidence_key=snapshot_evidence[0]
                            if snapshot_evidence
                            else None,
                            source_observation_id=observation_id,
                        )
            issue_count = analysis_db.execute(
                "SELECT COUNT(*) FROM review_issues WHERE run_id=?", (run_id,)
            ).fetchone()[0]
            analysis_db.execute(
                """
                UPDATE analysis_runs SET processing_ms=?,distinct_response_bodies=?,
                    verified_evidence=?,missing_evidence=?,corrupt_evidence=?,review_issues=?
                WHERE run_id=?
                """,
                (
                    max(0, int((time.monotonic() - started_clock) * 1000)),
                    len(verified_raw_hashes),
                    verified_count,
                    missing_count,
                    corrupt_count,
                    issue_count,
                    run_id,
                ),
            )
            analysis_db.commit()
            integrity = analysis_db.execute("PRAGMA integrity_check").fetchone()[0]
            foreign_key_errors = analysis_db.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()
            if integrity != "ok" or foreign_key_errors:
                raise AnalysisError(
                    f"Analysis database validation failed: integrity={integrity}, "
                    f"foreign_key_errors={len(foreign_key_errors)}"
                )
        finally:
            analysis_db.close()
        completed = True
        return run_id, source_archive_id, temporary_path
    finally:
        source_db.rollback()
        source_db.close()
        if temporary_path is not None:
            for sidecar in _sidecar_paths(temporary_path):
                sidecar.unlink(missing_ok=True)
            if not completed:
                temporary_path.unlink(missing_ok=True)


def rebuild_analysis(
    archive_path: Path = DEFAULT_ARCHIVE,
    analysis_path: Path = DEFAULT_ANALYSIS,
) -> dict[str, int | str]:
    """Rebuild derived data and atomically publish a validated analysis database."""
    started_clock = time.monotonic()
    source_path = Path(archive_path).expanduser().resolve(strict=True)
    if not source_path.is_file():
        raise AnalysisError(f"Source archive is not a regular file: {source_path}")
    output_path = Path(analysis_path).expanduser().resolve(strict=False)
    if _same_file(source_path, output_path):
        raise AnalysisError(
            "Source archive and analysis output must be different files"
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if _same_file(source_path, output_path):
        raise AnalysisError(
            "Source archive and analysis output must be different files"
        )
    _ensure_existing_output_is_analysis(output_path)
    run_id, source_archive_id, temporary_path = _write_analysis(
        source_path, output_path, started_clock
    )
    sidecars = [path for path in _sidecar_paths(output_path) if path.exists()]
    if sidecars:
        temporary_path.unlink(missing_ok=True)
        for path in _sidecar_paths(temporary_path):
            path.unlink(missing_ok=True)
        raise AnalysisError(
            "Refusing to replace an analysis database with active SQLite sidecars: "
            + ", ".join(str(path) for path in sidecars)
        )
    with closing(connect_analysis_read_only(temporary_path)) as db:
        row = db.execute(
            "SELECT source_urls,content_versions,structural_snapshots,distinct_response_bodies,verified_evidence,missing_evidence,corrupt_evidence,review_issues,processing_ms FROM analysis_runs WHERE run_id=?",
            (run_id,),
        ).fetchone()
    if row is None:
        temporary_path.unlink(missing_ok=True)
        raise AnalysisError("Completed temporary analysis run was not found")
    try:
        os.replace(temporary_path, output_path)
    except OSError:
        temporary_path.unlink(missing_ok=True)
        for path in _sidecar_paths(temporary_path):
            path.unlink(missing_ok=True)
        raise
    keys = (
        "source_urls",
        "content_versions",
        "structural_snapshots",
        "distinct_response_bodies",
        "verified_evidence",
        "missing_evidence",
        "corrupt_evidence",
        "review_issues",
        "processing_ms",
    )
    return {"source_archive_id": source_archive_id, **dict(zip(keys, row, strict=True))}


def connect_analysis_read_only(path: Path) -> sqlite3.Connection:
    from .database import connect_read_only

    return connect_read_only(path)


def analysis_summary(path: Path = DEFAULT_ANALYSIS) -> dict[str, int | str]:
    """Return the single completed analysis run without writing to it."""
    path = Path(path).expanduser().resolve(strict=True)
    with closing(connect_analysis_read_only(path)) as db:
        row = db.execute(
            """
            SELECT source_archive_id,source_state_sha256,implementation_version,
                source_urls,content_versions,structural_snapshots,
                distinct_response_bodies,verified_evidence,missing_evidence,
                corrupt_evidence,review_issues,processing_ms
            FROM analysis_runs ORDER BY started_at DESC LIMIT 1
            """
        ).fetchone()
        if row is None:
            raise AnalysisError("Analysis database has no completed run")
    keys = (
        "source_archive_id",
        "source_state_sha256",
        "implementation_version",
        "source_urls",
        "content_versions",
        "structural_snapshots",
        "distinct_response_bodies",
        "verified_evidence",
        "missing_evidence",
        "corrupt_evidence",
        "review_issues",
        "processing_ms",
    )
    return dict(zip(keys, row, strict=True))
