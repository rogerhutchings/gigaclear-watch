"""Archive Gigaclear residential terms and export a catalogue."""

import argparse
import csv
import gzip
import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup, NavigableString, Tag

import discovery
from discovery import INDEX, SITEMAP, canonical

ORIGIN = discovery.ORIGIN
SOURCES = (INDEX, SITEMAP)
STRUCTURAL_VERSION = 1
STRUCTURAL_TAGS = frozenset(
    [
        "main",
        "article",
        "section",
        "aside",
        "header",
        "footer",
        "nav",
        "hgroup",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "br",
        "hr",
        "blockquote",
        "pre",
        "figure",
        "figcaption",
        "details",
        "summary",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "table",
        "caption",
        "colgroup",
        "col",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
    ]
)
STRUCTURAL_ATTRIBUTES = {
    "ol": ("start", "reversed"),
    "li": ("value",),
    "col": ("span",),
    "colgroup": ("span",),
    "th": ("rowspan", "colspan", "scope", "headers"),
    "td": ("rowspan", "colspan", "headers"),
}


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


def resolve_href(base_url, href):
    href = href.strip()
    try:
        return urljoin(base_url, href)
    except ValueError:
        # Keep evidence of malformed links without failing the document.
        return href


def structural_events(main, base_url):
    stack = [(iter((main,)), None)]
    while stack:
        children, closing = stack[-1]
        node = next(children, None)
        if node is None:
            stack.pop()
            if closing:
                yield ("end", closing)
        elif type(node) is NavigableString:
            yield str(node)
        elif isinstance(node, Tag) and node.name not in {"script", "style", "template"}:
            attributes = {"id": node["id"]} if node.get("id") else {}
            for attr in STRUCTURAL_ATTRIBUTES.get(node.name, ()):
                if attr in node.attrs:
                    value = node[attr]
                    if isinstance(value, str):
                        value = value.strip()
                    attributes[attr] = True if attr == "reversed" else value
            if node.name == "a":
                for attr in ("name", "aria-label"):
                    if node.get(attr):
                        attributes[attr] = node[attr]
                if node.has_attr("href"):
                    attributes["href"] = resolve_href(base_url, node["href"])
            name = None
            if node.name in STRUCTURAL_TAGS or attributes:
                name = node.name
                yield ("start", name, attributes)
            stack.append((iter(node.children), name))


def structural_fingerprint(url, page):
    base = page.find("base", href=True)
    base_url = resolve_href(url, base["href"]) if base else url
    tokens = []
    text_parts = []
    preformatted_depth = 0
    for event in structural_events(page.main, base_url):
        if isinstance(event, str):
            text_parts.append(event)
        else:
            content = "".join(text_parts)
            if preformatted_depth:
                content = content.replace("\r\n", "\n").replace("\r", "\n")
            else:
                content = " ".join(content.split())
            if content:
                tokens.append(("text", content))
            text_parts.clear()
            tokens.append(event)
            if event[1] == "pre":
                preformatted_depth += 1 if event[0] == "start" else -1
    # Include the title so a previously seen main structure cannot substitute
    # for evidence captured under a different title.
    title = " ".join(page.title.get_text().split()) if page.title else ""
    payload = json.dumps(
        [STRUCTURAL_VERSION, title, tokens], separators=(",", ":"), sort_keys=True
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def parse(url, body):
    title, content, links, _ = parse_document(url, body)
    return title, content, links


def parse_document(url, body):
    return parsed_response(url, body)[:4]


def parsed_response(url, body):
    fingerprint = None
    if url == SITEMAP:
        tree = ElementTree.fromstring(body)
        candidates = [node.text for node in tree.findall(".//{*}loc") if node.text]
        title = "Sitemap"
        content = ""
    else:
        page = tree = BeautifulSoup(body, "html.parser", from_encoding="utf-8")
        if not page.main or not page.title:
            raise ValueError("Missing main content or title")
        title = " ".join(page.title.stripped_strings)
        content = "\n".join(
            " ".join(line.split()) for line in page.main.stripped_strings
        )
        if len(content) < 100 or "gigaclear" not in title.lower():
            raise ValueError("Unexpected document")
        candidates = (
            [a["href"] for a in page.main.select("a[href]")] if url == INDEX else []
        )
        fingerprint = structural_fingerprint(url, page)
    links = {result for item in candidates if (result := canonical(item))}
    if url in SOURCES:
        if not links:
            raise ValueError("No residential terms discovered")
        content += "\n" + "\n".join(sorted(links))
    return title, content, links, fingerprint, tree


def fetch(client, url):
    for attempt in range(3):
        time.sleep(1)
        try:
            response = client.get(url, follow_redirects=False)
            response.raise_for_status()
            return response.content
        except httpx.HTTPStatusError as error:
            if error.response.status_code < 500 or attempt == 2:
                raise
        except httpx.TransportError:
            if attempt == 2:
                raise
        time.sleep(2**attempt)


def has_table(db, table):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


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
        (url, STRUCTURAL_VERSION, fingerprint),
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
            STRUCTURAL_VERSION,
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
        if fingerprint is not None and previous and previous[1] == STRUCTURAL_VERSION:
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


def backfill_discovery(db):
    for url, kind, key in discovery.unscanned(db):
        if url not in SOURCES and canonical(url) != url:
            continue
        try:
            if kind == "version":
                evidence = read_content_version(db, url, key)
                provenance = {"version_digest": key}
            else:
                evidence = read_structural_snapshot(db, int(key))
                provenance = {"snapshot_id": int(key)}
            if evidence is None:
                raise EvidenceError("No retained evidence record")
            tree = parsed_response(url, evidence.body)[4]
            links = discovery.references(url, tree)
        except (ValueError, ElementTree.ParseError) as error:
            with db:
                discovery.mark_scan(db, url, kind, key, str(error))
            print("Skipped historical discovery", url, error, flush=True)
        else:
            with db:
                discovery.record(db, url, links, **provenance)
                discovery.mark_scan(db, url, kind, key)


def export(db, directory):
    temporary = directory / "catalogue.tmp"
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "url",
                "discovered_via",
                "last_check_utc",
                "status",
                "title",
                "last_good_capture_utc",
                "versions",
                "raw_sha256",
                "error",
            ]
        )
        for row in db.execute("""
        SELECT c.url,c.source,c.checked,c.status,v.title,v.captured,
        (SELECT COUNT(*) FROM versions WHERE url=c.url),v.raw_sha256,c.error
        FROM checks c LEFT JOIN versions v ON c.url=v.url AND v.digest=(
            SELECT digest FROM checks WHERE url=c.url AND digest IS NOT NULL ORDER BY id DESC LIMIT 1
        ) WHERE c.id=(SELECT MAX(id) FROM checks WHERE url=c.url) ORDER BY c.url
        """):
            writer.writerow(row)
    temporary.replace(directory / "catalogue.csv")


def collect(db, directory, download):
    initialise(db)
    backfill_discovery(db)
    first_check = db.execute("SELECT COALESCE(MAX(id),0)+1 FROM checks").fetchone()[0]
    errors = 0
    for url in SOURCES:
        status, _ = check(db, url, "seed", download, discover=True)
        errors += status == "error"
    found = discovery.direct_targets(db, first_check)
    if not errors:
        previous = {
            row[0]
            for row in db.execute(
                """
                SELECT DISTINCT url FROM checks
                WHERE source IN ('index','sitemap','index+sitemap') AND id<?
                """,
                (first_check,),
            )
        }
        for missing in sorted(previous - found.keys()):
            print("No longer listed by index or sitemap", missing)
    for url, labels in sorted(found.items()):
        status, _ = check(db, url, "+".join(labels), download, discover=True)
        errors += status == "error"
    extended = discovery.extended_targets(db, first_check, found)
    attempted = extended[: discovery.LIMIT]
    unavailable = 0
    for url, current in attempted:
        source = "extended-current" if current else "extended-history"
        status, _ = check(db, url, source, download, historical=not current)
        errors += status == "error"
        unavailable += status == "unavailable"
    export(db, directory)
    print(
        f"{len(found)} direct documents, {errors} errors including discovery sources",
        flush=True,
    )
    if extended:
        print(
            f"Extended discovery: {len(attempted)} checked, "
            f"{len(extended) - len(attempted)} deferred, {unavailable} historical unavailable",
            flush=True,
        )
    return int(bool(errors))


def summary(directory):
    archive = directory / "archive.sqlite3"
    if not archive.is_file():
        print(f"No archive found at {archive}")
        return

    structure_counts = None
    extended_counts = None
    with closing(
        sqlite3.connect(f"{archive.resolve().as_uri()}?mode=ro", uri=True)
    ) as db:
        counts = {}
        if has_table(db, "checks"):
            # Each collection checks the index first, even if that check fails.
            first_check = db.execute(
                "SELECT MAX(id) FROM checks WHERE url=? AND source='seed'", (INDEX,)
            ).fetchone()[0]
            counts = dict(
                db.execute(
                    "SELECT status, COUNT(*) FROM checks WHERE id>=? GROUP BY status",
                    (first_check,),
                )
            )
            extended_counts = db.execute(
                """
                SELECT COUNT(*) FILTER (WHERE source='extended-current'),
                    COUNT(*) FILTER (WHERE source='extended-history'),
                    COUNT(*) FILTER (WHERE status='unavailable')
                FROM checks WHERE id>=? AND source IN ('extended-current','extended-history')
                """,
                (first_check,),
            ).fetchone()
            if has_table(db, "structural_checks"):
                structure_counts = db.execute(
                    """
                    SELECT COUNT(*),COUNT(sc.changed),COUNT(*) FILTER (WHERE sc.changed IS NULL),
                        COUNT(*) FILTER (WHERE sc.changed=1),
                        COUNT(*) FILTER (WHERE sc.changed=1 AND c.status='unchanged')
                    FROM structural_checks sc JOIN checks c ON c.id=sc.check_id
                    WHERE c.id>=? AND c.digest IS NOT NULL
                    """,
                    (first_check,),
                ).fetchone()

    if not counts:
        print(f"No collection checks recorded in {archive}")
        return

    print("Latest collection (including discovery sources)")
    for status, label in (
        ("new", "New"),
        ("changed", "Changed"),
        ("unchanged", "Unchanged"),
        ("error", "Failed"),
    ):
        print(f"{label}: {counts.get(status, 0)}")
    if structure_counts and structure_counts[0]:
        total, comparable, baselines, changed, structural_only = structure_counts
        print(f"HTML structural observations: {total}")
        print(f"Comparable HTML observations: {comparable}")
        print(f"Baselines or comparison gaps: {baselines}")
        print(f"HTML fingerprint changes: {changed}")
        print(f"Structural-only changes: {structural_only}")
    if extended_counts and any(extended_counts):
        current, historical, unavailable = extended_counts
        print(f"Extended discovery checks: {current} current, {historical} historical")
        print(f"Historical targets unavailable: {unavailable}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--twice-daily", action="store_true", help="Repeat every 12 hours"
    )
    mode.add_argument(
        "--summary", action="store_true", help="Show latest collection counts"
    )
    args = parser.parse_args()
    if args.summary:
        summary(args.data)
        return 0

    args.data.mkdir(parents=True, exist_ok=True)
    with (
        sqlite3.connect(args.data / "archive.sqlite3") as db,
        httpx.Client(
            timeout=30,
            headers={"User-Agent": "GigaclearWatch/0.1 (personal terms archive)"},
        ) as client,
    ):
        while True:
            result = collect(db, args.data, lambda url: fetch(client, url))
            if not args.twice_daily:
                return result
            time.sleep(12 * 3600)


if __name__ == "__main__":
    raise SystemExit(main())
