"""Schema and read-only access for the derived analysis database."""

import sqlite3
from pathlib import Path

APPLICATION_ID = 0x4757414E
SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE analysis_runs(
    run_id TEXT PRIMARY KEY,
    source_archive_id TEXT NOT NULL,
    source_state_sha256 TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    implementation_version TEXT NOT NULL,
    started_at TEXT NOT NULL,
    processing_ms INTEGER NOT NULL,
    source_urls INTEGER NOT NULL,
    content_versions INTEGER NOT NULL,
    structural_snapshots INTEGER NOT NULL,
    distinct_response_bodies INTEGER NOT NULL,
    verified_evidence INTEGER NOT NULL,
    missing_evidence INTEGER NOT NULL,
    corrupt_evidence INTEGER NOT NULL,
    review_issues INTEGER NOT NULL
);
CREATE TABLE documents(
    document_key TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES analysis_runs(run_id),
    source_archive_id TEXT NOT NULL,
    url TEXT,
    listing_status TEXT NOT NULL DEFAULT 'unknown' CHECK (listing_status IN (
        'unknown', 'seed', 'listed', 'no_longer_listed', 'outside_seed_list'
    )),
    UNIQUE(run_id, url)
);
CREATE TABLE evidence(
    evidence_key TEXT PRIMARY KEY,
    document_key TEXT NOT NULL REFERENCES documents(document_key),
    source_archive_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('content_version', 'structural_snapshot')),
    content_digest TEXT,
    fingerprint_version INTEGER,
    fingerprint TEXT,
    raw_sha256 TEXT,
    captured_at TEXT,
    verification_status TEXT NOT NULL CHECK (
        verification_status IN ('verified', 'missing', 'corrupt')
    ),
    verification_error TEXT,
    CHECK (
        (kind='content_version'
            AND fingerprint_version IS NULL AND fingerprint IS NULL)
        OR
        (kind='structural_snapshot' AND content_digest IS NULL)
    ),
    UNIQUE(evidence_key, source_archive_id)
);
CREATE TABLE document_versions(
    document_key TEXT NOT NULL REFERENCES documents(document_key),
    content_digest TEXT,
    evidence_key TEXT PRIMARY KEY REFERENCES evidence(evidence_key),
    title TEXT
);
CREATE TABLE structural_snapshots(
    document_key TEXT NOT NULL REFERENCES documents(document_key),
    fingerprint_version INTEGER,
    fingerprint TEXT,
    evidence_key TEXT PRIMARY KEY REFERENCES evidence(evidence_key),
    version_digest TEXT
);
CREATE TABLE evidence_observations(
    source_archive_id TEXT NOT NULL,
    evidence_key TEXT NOT NULL REFERENCES evidence(evidence_key),
    observation_id INTEGER NOT NULL,
    observed_at TEXT,
    relationship TEXT NOT NULL CHECK (
        relationship IN ('content_digest_observation', 'structural_snapshot_observation')
    ),
    PRIMARY KEY(source_archive_id, evidence_key, observation_id, relationship),
    FOREIGN KEY(evidence_key, source_archive_id)
        REFERENCES evidence(evidence_key, source_archive_id)
);
CREATE TABLE classifications(
    classification_id INTEGER PRIMARY KEY,
    evidence_key TEXT NOT NULL REFERENCES document_versions(evidence_key),
    label TEXT NOT NULL,
    label_kind TEXT NOT NULL CHECK (label_kind IN ('primary', 'secondary')),
    rule_id TEXT NOT NULL,
    implementation_version TEXT NOT NULL,
    UNIQUE(evidence_key, label, label_kind)
);
CREATE UNIQUE INDEX one_primary_per_version ON classifications(evidence_key)
    WHERE label_kind='primary';
CREATE TABLE classification_evidence(
    classification_id INTEGER NOT NULL REFERENCES classifications(classification_id),
    signal_number INTEGER NOT NULL,
    rule_id TEXT NOT NULL,
    location TEXT NOT NULL,
    excerpt TEXT NOT NULL,
    PRIMARY KEY(classification_id, signal_number)
);
CREATE TABLE classification_review_issues(
    evidence_key TEXT PRIMARY KEY REFERENCES document_versions(evidence_key),
    issue_type TEXT NOT NULL CHECK (issue_type IN ('unknown', 'ambiguous')),
    detail TEXT NOT NULL
);
CREATE TABLE review_issues(
    issue_key TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES analysis_runs(run_id),
    document_key TEXT REFERENCES documents(document_key),
    evidence_key TEXT REFERENCES evidence(evidence_key),
    issue_type TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
    source_observation_id INTEGER,
    detail TEXT NOT NULL
);
CREATE INDEX evidence_by_document ON evidence(document_key, kind);
CREATE INDEX review_issues_by_run ON review_issues(run_id, severity, issue_type);
PRAGMA application_id = 1196900686;
PRAGMA user_version = 3;
"""


def connect_read_only(path: Path) -> sqlite3.Connection:
    """Open a valid analysis database without allowing writes."""
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    app_id = db.execute("PRAGMA application_id").fetchone()[0]
    if app_id != APPLICATION_ID:
        db.close()
        raise ValueError(f"Not a Gigaclear Watch analysis database: {path}")
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='analysis_runs'"
    ).fetchone():
        db.close()
        raise ValueError(f"Analysis database schema is incomplete: {path}")
    return db
