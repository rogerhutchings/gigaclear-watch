"""HTTP requests and collection orchestration."""

import time
from xml.etree import ElementTree

import httpx

from . import archive, discovery
from .discovery import SOURCES, canonical
from .evidence import EvidenceError, read_content_version, read_structural_snapshot
from .parsing import parsed_response
from .reporting import export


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


def collect(db, directory, download):
    archive.initialise(db)
    backfill_discovery(db)
    first_check = db.execute("SELECT COALESCE(MAX(id),0)+1 FROM checks").fetchone()[0]
    errors = 0
    for url in SOURCES:
        status, _ = archive.check(db, url, "seed", download, discover=True)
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
        status, _ = archive.check(db, url, "+".join(labels), download, discover=True)
        errors += status == "error"
    extended = discovery.extended_targets(db, first_check, found)
    attempted = extended[: discovery.LIMIT]
    unavailable = 0
    for url, current in attempted:
        source = "extended-current" if current else "extended-history"
        status, _ = archive.check(db, url, source, download, historical=not current)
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
