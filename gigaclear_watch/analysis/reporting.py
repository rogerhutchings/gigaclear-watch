"""Read-only reports from the derived classification database."""

import csv
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from textwrap import shorten, wrap

from .classification import CATEGORIES, LABELS
from .database import SCHEMA_VERSION, connect_read_only

LISTING_NAMES = {
    "seed": "Discovery seed",
    "listed": "Listed by a seed",
    "no_longer_listed": "No longer listed by the index or sitemap",
    "outside_seed_list": "Outside the current index and sitemap lists",
    "unknown": "Listing status unknown",
}


def _inventory(db, history):
    rows = db.execute(
        """
        WITH observations AS (
            SELECT evidence_key,MAX(observation_id) AS last_check
            FROM evidence_observations WHERE relationship='content_digest_observation'
            GROUP BY evidence_key
        ), ranked AS (
            SELECT d.document_key,d.url,d.listing_status,v.title,v.evidence_key,v.content_digest,
                e.captured_at,e.verification_status,o.last_check,
                ROW_NUMBER() OVER (
                    PARTITION BY d.document_key
                    ORDER BY (e.verification_status='verified') DESC NULLS LAST,
                        o.last_check DESC,julianday(e.captured_at) DESC,v.evidence_key
                ) AS rank
            FROM documents d LEFT JOIN document_versions v USING(document_key)
            LEFT JOIN evidence e USING(evidence_key)
            LEFT JOIN observations o USING(evidence_key)
        )
        SELECT r.url,r.title,c.label AS primary_category,r.listing_status,
            r.verification_status,r.evidence_key,r.content_digest,r.captured_at,
            r.last_check AS last_observation_id,o.observed_at AS last_observed_at,
            q.issue_type AS classification_review,q.detail AS review_detail,
            (SELECT COUNT(*) FROM review_issues i WHERE i.document_key=r.document_key)
                AS document_integrity_issues
        FROM ranked r
        LEFT JOIN classifications c ON c.evidence_key=r.evidence_key AND c.label_kind='primary'
        LEFT JOIN classification_review_issues q ON q.evidence_key=r.evidence_key
        LEFT JOIN evidence_observations o ON o.evidence_key=r.evidence_key
            AND o.observation_id=r.last_check AND o.relationship='content_digest_observation'
        WHERE ? OR r.rank=1
        ORDER BY r.url,r.rank
        """,
        (history,),
    ).fetchall()
    labels = defaultdict(list)
    for key, label in db.execute(
        "SELECT evidence_key,label FROM classifications WHERE label_kind='secondary' ORDER BY label"
    ):
        labels[key].append(label)
    return [
        {
            "url": row["url"],
            "title": row["title"],
            "primary_category": row["primary_category"],
            "secondary_labels": labels.get(row["evidence_key"], []),
            **{key: row[key] for key in row.keys()[3:]},
        }
        for row in rows
    ]


def _rationale(db, evidence_key):
    return db.execute(
        """
        SELECT c.label_kind,c.label,c.rule_id,c.implementation_version,
            s.rule_id AS signal_rule,s.location,s.excerpt
        FROM classifications c JOIN classification_evidence s USING(classification_id)
        WHERE c.evidence_key=?
        ORDER BY c.label_kind,c.label,s.signal_number
        """,
        (evidence_key,),
    )


def _print_summary(db, rows, history):
    categories = Counter(row["primary_category"] for row in rows)
    labels = Counter(label for row in rows for label in row["secondary_labels"])
    unknown = categories.pop("unknown", 0)
    uninspected = categories.pop(None, 0)
    unit = "versions" if history else "documents"
    print(f"Total distinct documents: {len({row['url'] for row in rows})}")
    if history:
        print(
            f"Retained content versions: {sum(bool(row['evidence_key']) for row in rows)}"
        )
    print(f"Classified {unit}: {sum(categories.values())}")
    print(f"Unknown {unit}: {unknown}")
    print(f"Uninspected {'rows' if history else 'documents'}: {uninspected}")
    print(
        f"Classification review issues ({unit} shown): {sum(bool(row['classification_review']) for row in rows)}"
    )
    print(
        f"Evidence integrity issues (whole archive): {db.execute('SELECT COUNT(*) FROM review_issues').fetchone()[0]}"
    )
    for heading, counts, names in (
        ("Primary categories", {**categories, "unknown": unknown}, CATEGORIES),
        ("Secondary labels", labels, LABELS),
    ):
        print(f"\n{heading}")
        for name, description in sorted(names.items()):
            print(f"  {counts.get(name, 0):>4}  {name}  ({description})")


def _print_document(db, row, explain):
    category = row["primary_category"]
    print(
        f"{shorten(row['title'] or '(title unavailable)', width=74, placeholder='…')}  [{category or 'uninspected'}]"
    )
    print(f"  {row['url'] or '(URL unavailable)'}")
    print(f"  {LISTING_NAMES[row['listing_status']]}")
    if row["last_observed_at"]:
        print(
            f"  Last retained observation: {row['last_observed_at']} (#{row['last_observation_id']})"
        )
    elif row["captured_at"]:
        print(f"  Captured: {row['captured_at']} (no matching successful observation)")
    if row["secondary_labels"]:
        for line in wrap(
            "  Labels: " + ", ".join(row["secondary_labels"]),
            width=84,
            subsequent_indent="    ",
        ):
            print(line)
    if row["classification_review"]:
        print(f"  Classification review: {row['classification_review']}")
    if row["document_integrity_issues"]:
        print(
            f"  Evidence integrity issues for URL: {row['document_integrity_issues']}"
        )
    if explain:
        if row["review_detail"]:
            for line in wrap(
                row["review_detail"],
                width=84,
                initial_indent="  ",
                subsequent_indent="  ",
            ):
                print(line)
        if row["evidence_key"]:
            print(f"  Evidence: {row['evidence_key']}")
        previous = None
        for signal in _rationale(db, row["evidence_key"]):
            label = (signal["label_kind"], signal["label"])
            if label != previous:
                print(
                    f"  {label[0]} {label[1]}: {signal['rule_id']} (rules {signal['implementation_version']})"
                )
                previous = label
            for line in wrap(
                f"{signal['signal_rule']} / {signal['location']}: {signal['excerpt']}",
                width=84,
                initial_indent="    ",
                subsequent_indent="      ",
            ):
                print(line)


CSV_FIELDS = (
    "url",
    "title",
    "primary_category",
    "secondary_labels",
    "listing_status",
    "verification_status",
    "evidence_key",
    "content_digest",
    "captured_at",
    "last_observation_id",
    "last_observed_at",
    "classification_review",
    "review_detail",
    "document_integrity_issues",
)


def classification_report(
    path,
    *,
    summary=False,
    history=False,
    category=None,
    label=None,
    review=False,
    explain=None,
    as_csv=False,
):
    with closing(connect_read_only(path.expanduser())) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise ValueError(
                "Classification reports require a current analysis rebuild"
            )
        db.row_factory = sqlite3.Row
        rows = _inventory(db, history)
        if summary:
            _print_summary(db, rows, history)
            return
        rows = [
            row
            for row in rows
            if (category is None or category == row["primary_category"])
            and (label is None or label in row["secondary_labels"])
            and (
                not review
                or row["classification_review"]
                or row["document_integrity_issues"]
            )
            and (explain is None or explain in (row["url"], row["evidence_key"]))
        ]
        if explain is not None and not rows:
            raise ValueError(f"No matching document or content version: {explain}")
        if as_csv:
            writer = csv.DictWriter(sys.stdout, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(
                {**row, "secondary_labels": " ".join(row["secondary_labels"])}
                for row in rows
            )
        elif not rows:
            print("No documents match.")
        else:
            for row in rows:
                _print_document(db, row, explain is not None)
                print()
