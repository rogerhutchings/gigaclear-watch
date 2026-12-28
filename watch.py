"""Archive Gigaclear residential terms and export a catalogue."""

import argparse
import csv
import gzip
import hashlib
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup

ORIGIN = "https://www.gigaclear.com"
INDEX = ORIGIN + "/residential-terms-conditions"
SITEMAP = ORIGIN + "/sitemap"
SOURCES = (INDEX, SITEMAP)


def canonical(link):
    parts = urlsplit(urljoin(INDEX, link))
    if parts.scheme != "https" or parts.netloc not in {
        "gigaclear.com",
        "www.gigaclear.com",
    }:
        return None
    path = parts.path.rstrip("/")
    if re.fullmatch(r"/residential-terms-conditions/[a-zA-Z0-9_-]+", path):
        return ORIGIN + path
    return None


def parse(url, body):
    if url == SITEMAP:
        root = ElementTree.fromstring(body)
        candidates = [node.text for node in root.findall(".//{*}loc") if node.text]
        title = "Sitemap"
        content = ""
    else:
        page = BeautifulSoup(body, "html.parser", from_encoding="utf-8")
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
    links = {result for item in candidates if (result := canonical(item))}
    if url in SOURCES:
        if not links:
            raise ValueError("No residential terms discovered")
        content += "\n" + "\n".join(sorted(links))
    return title, content, links


def fetch(client, url):
    for attempt in range(3):
        time.sleep(1)
        try:
            response = client.get(url)
            response.raise_for_status()
            return response.content
        except httpx.HTTPStatusError as error:
            if error.response.status_code < 500 or attempt == 2:
                raise
        except httpx.TransportError:
            if attempt == 2:
                raise
        time.sleep(2**attempt)


def initialise(db):
    db.executescript("""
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


def check(db, url, source, download):
    try:
        body = download(url)
        title, content, links = parse(url, body)
    except (httpx.HTTPError, ValueError, ElementTree.ParseError) as error:
        with db:
            db.execute(
                "INSERT INTO checks(checked,url,source,status,error) VALUES(?,?,?,'error',?)",
                (datetime.now(UTC).isoformat(), url, source, str(error)),
            )
        print("ERROR", url, error, flush=True)
        return "error", set()
    captured = datetime.now(UTC).isoformat()
    digest = hashlib.sha256((title + "\n" + content).encode()).hexdigest()
    previous = db.execute(
        "SELECT digest FROM checks WHERE url=? AND digest IS NOT NULL ORDER BY id DESC LIMIT 1",
        (url,),
    ).fetchone()
    status = (
        "new" if not previous else "unchanged" if previous[0] == digest else "changed"
    )
    with db:
        if status != "unchanged":
            db.execute(
                "INSERT OR IGNORE INTO versions VALUES(?,?,?,?,?,?,?)",
                (
                    url,
                    digest,
                    captured,
                    title,
                    content,
                    hashlib.sha256(body).hexdigest(),
                    gzip.compress(body),
                ),
            )
        db.execute(
            "INSERT INTO checks(checked,url,source,status,digest) VALUES(?,?,?,?,?)",
            (captured, url, source, status, digest),
        )
    print(status, url, flush=True)
    return status, links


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
    found = {}
    errors = 0
    for url, label in zip(SOURCES, ("index", "sitemap"), strict=True):
        status, links = check(db, url, "seed", download)
        errors += status == "error"
        for link in links:
            found.setdefault(link, []).append(label)
    previous = {
        row[0]
        for row in db.execute("SELECT DISTINCT url FROM checks WHERE source!='seed'")
    }
    for missing in sorted(previous - found.keys()):
        print("No longer listed in available sources", missing)
    for url, labels in sorted(found.items()):
        status, _ = check(db, url, "+".join(labels), download)
        errors += status == "error"
    export(db, directory)
    print(f"{len(found)} linked documents, {errors} errors including discovery sources")
    return int(bool(errors))


def summary(directory):
    archive = directory / "archive.sqlite3"
    if not archive.is_file():
        print(f"No archive found at {archive}")
        return

    with closing(
        sqlite3.connect(f"{archive.resolve().as_uri()}?mode=ro", uri=True)
    ) as db:
        has_checks = db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='checks'"
        ).fetchone()
        counts = {}
        if has_checks:
            # Each collection checks the index first, even if that check fails.
            counts = dict(
                db.execute(
                    """
                    SELECT status, COUNT(*) FROM checks
                    WHERE id >= (SELECT MAX(id) FROM checks WHERE url=? AND source='seed')
                    GROUP BY status
                    """,
                    (INDEX,),
                )
            )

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
