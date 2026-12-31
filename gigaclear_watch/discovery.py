"""URL policy, provenance and scheduling for bounded document discovery."""

import re
from urllib.parse import urljoin, urlsplit

ORIGIN = "https://www.gigaclear.com"
INDEX = ORIGIN + "/residential-terms-conditions"
SITEMAP = ORIGIN + "/sitemap"
SOURCES = (INDEX, SITEMAP)
HOSTS = {"gigaclear.com", "www.gigaclear.com"}
ADDITIONAL_PATHS = frozenset(
    {
        "/legal/terms-and-conditions-for-residential-customers",
        "/legal/terms-and-conditions-for-residential-customers/smart-wifi-service-terms-and-conditions",
        "/help-support/in-contract-offer",
        "/legal/early-termination-charges",
        "/legal/charges-guide",
    }
)
LIMIT = 10


def canonical(link):
    """Legacy seed digest URL rule."""
    parts = urlsplit(urljoin(INDEX, link))
    if parts.scheme != "https" or parts.netloc not in HOSTS:
        return None
    path = parts.path.rstrip("/")
    if re.fullmatch(r"/residential-terms-conditions/[a-zA-Z0-9_-]+", path):
        return ORIGIN + path
    return None


def fetch_url(resolved):
    parts = urlsplit(resolved)
    if parts.scheme != "https" or parts.netloc not in HOSTS:
        return None
    if parts.path in ADDITIONAL_PATHS:
        return ORIGIN + parts.path
    return canonical(resolved)


def html_base(url, page):
    base = page.find("base", href=True)
    if base is not None:
        try:
            candidate = urljoin(url, base["href"].strip())
            parts = urlsplit(candidate)
            if parts.scheme == "file" or (
                parts.scheme in {"http", "https", "ftp"}
                and parts.hostname
                and not any(char.isspace() or char == "\\" for char in parts.netloc)
            ):
                # Accessing port also rejects malformed or out-of-range ports.
                _ = parts.port
                return candidate
        except ValueError:
            pass
    return url


def references(url, tree):
    if url == SITEMAP:
        base = url
        anchors = ((node.text, "") for node in tree.findall(".//{*}loc") if node.text)
    else:
        base = html_base(url, tree)
        anchors = (
            (a["href"], " ".join(a.get_text(" ", strip=True).split()))
            for a in tree.main.select("a[href]")
        )
    found = {}
    for href, text in anchors:
        try:
            resolved = urljoin(base, href.strip())
            target = fetch_url(resolved)
        except ValueError:
            resolved, target = "", None
        found[href, resolved, target, text] = None
    return tuple(found)


def initialise(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS discovery_links(
            source_url TEXT NOT NULL,
            href TEXT NOT NULL,
            resolved_url TEXT NOT NULL,
            target_url TEXT,
            link_text TEXT NOT NULL,
            source TEXT NOT NULL,
            depth INTEGER NOT NULL,
            version_digest TEXT,
            snapshot_id INTEGER REFERENCES structural_snapshots(id),
            last_live_check_id INTEGER REFERENCES checks(id),
            CHECK (version_digest IS NOT NULL OR snapshot_id IS NOT NULL OR last_live_check_id IS NOT NULL),
            CHECK (version_digest IS NULL OR snapshot_id IS NULL),
            PRIMARY KEY(source_url,href,resolved_url,link_text),
            FOREIGN KEY(source_url,version_digest) REFERENCES versions(url,digest)
        ) WITHOUT ROWID
        """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS discovery_scans(
            url TEXT NOT NULL,
            kind TEXT NOT NULL,
            evidence_key TEXT NOT NULL,
            error TEXT,
            PRIMARY KEY(url,kind,evidence_key)
        ) WITHOUT ROWID
        """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS http_outcomes(
            check_id INTEGER PRIMARY KEY REFERENCES checks(id),
            status_code INTEGER NOT NULL,
            location TEXT
        )
        """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS discovery_queue(
            url TEXT PRIMARY KEY,
            entered_check_id INTEGER NOT NULL REFERENCES checks(id)
        ) WITHOUT ROWID
        """)


def record(db, url, links, *, check_id=None, version_digest=None, snapshot_id=None):
    source, depth = {INDEX: ("index", 1), SITEMAP: ("sitemap", 1)}.get(
        url, ("campaign", 2)
    )
    db.executemany(
        """
        INSERT INTO discovery_links
            (source_url,href,resolved_url,target_url,link_text,source,depth,
             version_digest,snapshot_id,last_live_check_id)
        VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(source_url,href,resolved_url,link_text) DO UPDATE SET
            version_digest=CASE WHEN discovery_links.snapshot_id IS NULL
                THEN COALESCE(discovery_links.version_digest,excluded.version_digest) END,
            snapshot_id=CASE WHEN discovery_links.version_digest IS NULL
                THEN COALESCE(discovery_links.snapshot_id,excluded.snapshot_id) END,
            last_live_check_id=COALESCE(excluded.last_live_check_id,discovery_links.last_live_check_id)
        """,
        (
            (
                url,
                href,
                resolved,
                target,
                text,
                source,
                depth,
                version_digest,
                snapshot_id,
                check_id,
            )
            for href, resolved, target, text in links
        ),
    )


def unscanned(db):
    # Match the retained body's capture, not a later check with the same digest.
    return db.execute(
        """
        WITH evidence AS (
            SELECT url,'version' AS kind,digest AS evidence_key,captured,digest,NULL AS snapshot_id
            FROM versions
            UNION ALL
            SELECT url,'snapshot',CAST(id AS TEXT),captured,NULL,id
            FROM structural_snapshots WHERE version_digest IS NULL
        )
        SELECT e.url,e.kind,e.evidence_key FROM evidence e
        WHERE NOT EXISTS (
            SELECT 1 FROM discovery_scans s
            WHERE (s.url,s.kind,s.evidence_key)=(e.url,e.kind,e.evidence_key)
        ) AND (e.url IN (?,?) OR EXISTS (
            SELECT 1 FROM checks c LEFT JOIN structural_checks sc ON sc.check_id=c.id
            WHERE c.url=e.url AND c.checked=e.captured
                AND c.source IN ('index','sitemap','index+sitemap')
                AND (c.digest=e.digest OR sc.snapshot_id=e.snapshot_id)
        ))
        ORDER BY e.url,e.kind,e.evidence_key
        """,
        (INDEX, SITEMAP),
    ).fetchall()


def mark_scan(db, url, kind, key, error=None):
    db.execute("INSERT INTO discovery_scans VALUES(?,?,?,?)", (url, kind, key, error))


def direct_targets(db, first_check):
    found = {}
    for target, source in db.execute(
        """
        SELECT DISTINCT target_url,source FROM discovery_links
        WHERE depth=1 AND last_live_check_id>=? AND target_url IS NOT NULL
        ORDER BY source
        """,
        (first_check,),
    ):
        if canonical(target):
            found.setdefault(target, []).append(source)
    return found


def extended_targets(db, first_check, direct):
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            """
            WITH targets AS (
                SELECT target_url AS url,MAX(COALESCE(last_live_check_id>=?,0)) AS current
                FROM discovery_links WHERE target_url IS NOT NULL AND target_url!=source_url
                GROUP BY target_url
            )
            SELECT t.url,t.current,COALESCE(c.id,0) FROM targets t
            LEFT JOIN checks c ON c.id=(SELECT MAX(id) FROM checks WHERE url=t.url)
            LEFT JOIN http_outcomes h ON h.check_id=c.id
            WHERE t.current OR (
                NOT EXISTS (SELECT 1 FROM versions WHERE url=t.url)
                AND COALESCE(h.status_code NOT IN (404,410) AND h.status_code NOT BETWEEN 300 AND 399,1)
            )
            """,
            (first_check,),
        )
        eligible = {
            url: (bool(current), last_check)
            for url, current, last_check in rows
            if url not in direct
        }
        entered = dict(db.execute("SELECT url,entered_check_id FROM discovery_queue"))
        db.executemany(
            "DELETE FROM discovery_queue WHERE url=?",
            ((url,) for url in entered.keys() - eligible.keys()),
        )
        db.executemany(
            "INSERT INTO discovery_queue VALUES(?,?)",
            ((url, first_check) for url in eligible.keys() - entered.keys()),
        )

    # A recorded attempt moves a target behind anyone already waiting, even
    # when many new targets join the queue on the next pass.
    ordered = sorted(
        eligible,
        key=lambda url: (max(entered.get(url, first_check), eligible[url][1]), url),
    )
    return [(url, eligible[url][0]) for url in ordered]
