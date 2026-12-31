"""SQLite schema, migration, and archive persistence."""

import gzip
import hashlib
import sqlite3
from datetime import UTC, datetime
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup

from . import discovery, parsing
from .discovery import SITEMAP
from .evidence import EvidenceError, has_table, verified_body
from .parsing import parsed_response, structural_fingerprint


def enforce_foreign_keys(db):
    enabled = db.execute("PRAGMA foreign_keys").fetchone()
    if enabled and enabled[0]:
        return
    if db.in_transaction:
        raise sqlite3.ProgrammingError(
            "Archive writes require SQLite foreign keys to be enabled before starting a transaction"
        )
    db.execute("PRAGMA foreign_keys=ON")
    enabled = db.execute("PRAGMA foreign_keys").fetchone()
    if not enabled or not enabled[0]:
        raise sqlite3.NotSupportedError("SQLite foreign key enforcement is unavailable")


def initialise(db):
    enforce_foreign_keys(db)
    with db:
        db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS versions(
            url TEXT, digest TEXT, captured TEXT, title TEXT, content TEXT,
            raw_sha256 TEXT, raw_gzip BLOB, PRIMARY KEY(url,digest)
        );
        CREATE TABLE IF NOT EXISTS checks(
            id INTEGER PRIMARY KEY, checked TEXT, url TEXT, source TEXT,
            status TEXT, digest TEXT, error TEXT
        );
        CREATE INDEX IF NOT EXISTS by_page ON checks(url,id);
        """)
        migrating = not has_table(db, "structural_snapshots")
        db.execute("""
            CREATE TABLE IF NOT EXISTS structural_snapshots(
                id INTEGER PRIMARY KEY,
                url TEXT NOT NULL,
                fingerprint_version INTEGER NOT NULL,
                fingerprint TEXT NOT NULL,
                captured TEXT NOT NULL,
                raw_sha256 TEXT NOT NULL,
                raw_gzip BLOB,
                version_digest TEXT,
                UNIQUE(url,fingerprint_version,fingerprint),
                CHECK ((raw_gzip IS NULL) != (version_digest IS NULL)),
                FOREIGN KEY (url,version_digest) REFERENCES versions(url,digest)
            )
            """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS structural_checks(
                check_id INTEGER PRIMARY KEY REFERENCES checks(id),
                snapshot_id INTEGER NOT NULL REFERENCES structural_snapshots(id),
                changed INTEGER CHECK (changed IN (0,1))
            )
            """)
        if migrating:
            backfill_structures(db)
        discovery.initialise(db)


def save_snapshot(db, url, fingerprint, captured, raw_sha256, digest, body):
    snapshot = db.execute(
        """
        SELECT id FROM structural_snapshots
        WHERE url=? AND fingerprint_version=? AND fingerprint=?
        """,
        (url, parsing.STRUCTURAL_VERSION, fingerprint),
    ).fetchone()
    if snapshot:
        return snapshot[0]
    reuse = db.execute(
        "SELECT 1 FROM versions WHERE url=? AND digest=? AND raw_sha256=? AND raw_gzip IS NOT NULL",
        (url, digest, raw_sha256),
    ).fetchone()
    return db.execute(
        """
        INSERT INTO structural_snapshots
            (url,fingerprint_version,fingerprint,captured,raw_sha256,raw_gzip,version_digest)
        VALUES(?,?,?,?,?,?,?)
        """,
        (
            url,
            parsing.STRUCTURAL_VERSION,
            fingerprint,
            captured,
            raw_sha256,
            None if reuse else gzip.compress(body),
            digest if reuse else None,
        ),
    ).lastrowid


def backfill_structures(db):
    # Only a matching capture time identifies the check that saved a legacy body.
    for url, digest, captured, raw_sha256, raw_gzip, check_id in db.execute(
        """
        SELECT v.url,v.digest,v.captured,v.raw_sha256,v.raw_gzip,(
            SELECT CASE WHEN COUNT(*)=1 THEN MIN(c.id) END FROM checks c
            WHERE c.url=v.url AND c.digest=v.digest AND c.checked=v.captured
                AND c.status IN ('new','changed')
        )
        FROM versions v WHERE v.url!=? AND v.raw_gzip IS NOT NULL
        ORDER BY v.captured,v.url,v.digest
        """,
        (SITEMAP,),
    ):
        try:
            body = verified_body(
                raw_gzip, raw_sha256, f"content version {digest} of {url}"
            )
        except EvidenceError:
            # The discovery scan will record the evidence gap without using this body.
            continue
        page = BeautifulSoup(body, "html.parser", from_encoding="utf-8")
        if page.main is None:
            continue
        fingerprint = structural_fingerprint(url, page)
        snapshot = save_snapshot(
            db, url, fingerprint, captured, raw_sha256, digest, body
        )
        if check_id is not None:
            db.execute(
                "INSERT INTO structural_checks(check_id,snapshot_id) VALUES(?,?)",
                (check_id, snapshot),
            )


def check(db, url, source, download, *, discover=False, historical=False):
    enforce_foreign_keys(db)
    try:
        body = download(url)
        title, content, links, fingerprint, tree = parsed_response(url, body)
    except (httpx.HTTPError, ValueError, ElementTree.ParseError) as error:
        response = error.response if isinstance(error, httpx.HTTPStatusError) else None
        code = response.status_code if response is not None else None
        status = "unavailable" if historical and code in (404, 410) else "error"
        with db:
            check_id = db.execute(
                "INSERT INTO checks(checked,url,source,status,error) VALUES(?,?,?,?,?)",
                (datetime.now(UTC).isoformat(), url, source, status, str(error)),
            ).lastrowid
            if code is not None:
                db.execute(
                    "INSERT INTO http_outcomes VALUES(?,?,?)",
                    (check_id, code, response.headers.get("location")),
                )
        print(status.upper(), url, error, flush=True)
        return status, set()
    digest = hashlib.sha256((title + "\n" + content).encode()).hexdigest()
    raw_sha256 = hashlib.sha256(body).hexdigest()
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        captured = datetime.now(UTC).isoformat()
        previous = db.execute(
            """
            SELECT c.digest,s.fingerprint_version,s.fingerprint FROM checks c
            LEFT JOIN structural_checks sc ON sc.check_id=c.id
            LEFT JOIN structural_snapshots s ON s.id=sc.snapshot_id
            WHERE c.url=? AND c.digest IS NOT NULL ORDER BY c.id DESC LIMIT 1
            """,
            (url,),
        ).fetchone()
        status = (
            "new"
            if not previous
            else "unchanged"
            if previous[0] == digest
            else "changed"
        )
        structural_change = None
        if (
            fingerprint is not None
            and previous
            and previous[1] == parsing.STRUCTURAL_VERSION
        ):
            structural_change = fingerprint != previous[2]
        if status != "unchanged":
            db.execute(
                "INSERT OR IGNORE INTO versions VALUES(?,?,?,?,?,?,?)",
                (
                    url,
                    digest,
                    captured,
                    title,
                    content,
                    raw_sha256,
                    gzip.compress(body),
                ),
            )
        check_id = db.execute(
            "INSERT INTO checks(checked,url,source,status,digest) VALUES(?,?,?,?,?)",
            (captured, url, source, status, digest),
        ).lastrowid
        if fingerprint is not None:
            snapshot = save_snapshot(
                db, url, fingerprint, captured, raw_sha256, digest, body
            )
            db.execute(
                "INSERT INTO structural_checks(check_id,snapshot_id,changed) VALUES(?,?,?)",
                (check_id, snapshot, structural_change),
            )
        if discover:
            discovery.record(
                db, url, discovery.references(url, tree), check_id=check_id
            )
    suffix = " (HTML fingerprint changed)" if structural_change else ""
    print(f"{status} {url}{suffix}", flush=True)
    return status, links
