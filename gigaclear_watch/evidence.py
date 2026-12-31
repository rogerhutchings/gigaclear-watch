"""Read and verify retained archive response bodies."""

import gzip
import hashlib
import zlib
from dataclasses import dataclass


@dataclass(frozen=True)
class ContentEvidence:
    """Original response saved for one legacy content version."""

    url: str
    digest: str
    captured: str
    raw_sha256: str
    body: bytes


@dataclass(frozen=True)
class StructuralEvidence:
    """Representative response shared by observations of one structure."""

    snapshot_id: int
    url: str
    fingerprint_version: int
    fingerprint: str
    captured: str
    raw_sha256: str
    body: bytes
    version_digest: str | None


class EvidenceError(ValueError):
    """The archive has an evidence record whose body cannot be verified."""


def verified_body(raw_gzip, raw_sha256, description):
    if raw_gzip is None:
        raise EvidenceError(f"No retained response body for {description}")
    try:
        body = gzip.decompress(raw_gzip)
    except (EOFError, OSError, TypeError, zlib.error) as error:
        raise EvidenceError(f"Invalid gzip response body for {description}") from error
    actual = hashlib.sha256(body).hexdigest()
    if actual != raw_sha256:
        raise EvidenceError(
            f"Raw SHA-256 mismatch for {description}: expected {raw_sha256}, got {actual}"
        )
    return body


def read_content_version(db, url, digest) -> ContentEvidence | None:
    """Return verified content evidence, or None if the version record is absent."""
    if not has_table(db, "versions"):
        return None
    row = db.execute(
        "SELECT captured,raw_sha256,raw_gzip FROM versions WHERE url=? AND digest=?",
        (url, digest),
    ).fetchone()
    if row is None:
        return None
    captured, raw_sha256, raw_gzip = row
    body = verified_body(raw_gzip, raw_sha256, f"content version {digest} of {url}")
    return ContentEvidence(url, digest, captured, raw_sha256, body)


def read_structural_snapshot(db, snapshot_id) -> StructuralEvidence | None:
    """Return verified representative evidence, or None if the snapshot is absent."""
    if not has_table(db, "structural_snapshots"):
        return None
    row = db.execute(
        """
        SELECT s.url,s.fingerprint_version,s.fingerprint,s.captured,s.raw_sha256,
            COALESCE(s.raw_gzip,v.raw_gzip),s.version_digest,v.raw_sha256
        FROM structural_snapshots s
        LEFT JOIN versions v ON v.url=s.url AND v.digest=s.version_digest
        WHERE s.id=?
        """,
        (snapshot_id,),
    ).fetchone()
    if row is None:
        return None
    url, version, fingerprint, captured, raw_sha256, raw_gzip, digest, version_sha = row
    description = f"structural snapshot {snapshot_id} of {url}"
    body = verified_body(raw_gzip, raw_sha256, description)
    if digest is not None and version_sha != raw_sha256:
        raise EvidenceError(
            f"Raw SHA-256 mismatch for {description}: referenced content version "
            f"{digest} records {version_sha}, expected {raw_sha256}"
        )
    return StructuralEvidence(
        snapshot_id, url, version, fingerprint, captured, raw_sha256, body, digest
    )


def has_table(db, table):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )
