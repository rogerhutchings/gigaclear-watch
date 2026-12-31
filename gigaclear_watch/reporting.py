"""Catalogue export and read-only collection summaries."""

import csv
import sqlite3
from contextlib import closing

from .discovery import INDEX
from .evidence import has_table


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
