"""GC-05c chronology, scope counting and observation regressions."""

import json
import sqlite3
from contextlib import closing

import pytest

from gigaclear_watch import archive
from gigaclear_watch.analysis.cli import main
from gigaclear_watch.analysis.eligibility_insights import historical_insights
from gigaclear_watch.analysis.eligibility_timeline import (
    TimelineFilters,
    eligibility_timeline,
)
from gigaclear_watch.discovery import SITEMAP

BASE = "https://www.gigaclear.com/residential-terms-conditions/"
DEFINITION = (
    "You qualify as a New Customer if at least 60 days have passed since services at the "
    "relevant property—previously received by you or any member of your household—were disconnected."
)
NEW = (
    "This Promotion is only available to new residential customers who place a qualifying "
    "order during the Promotion Period."
)
FIXED = "The offer will run from 15th December 2026 until 3rd January 2027 inclusive."


def page(name, *blocks):
    return f"<title>{name} | Gigaclear</title><main><h1>{name}</h1>{''.join(blocks)}</main>".encode()


def save(db, name, body):
    archive.check(db, name if name == SITEMAP else BASE + name, "index", lambda _: body)


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "archive.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        archive.initialise(db)
        yield path, db


def test_campaign_counts_keep_duplicates_and_identical_distinct_campaigns(source):
    path, db = source
    for name, occurrences in (("first", 2), ("second", 1)):
        save(
            db,
            name,
            page(
                f"{name.title()} Offer December 2026",
                f"<p>{FIXED}</p>",
                *[f"<p>{DEFINITION}</p>"] * occurrences,
            ),
        )

    timeline = eligibility_timeline(path)
    insights = historical_insights(timeline)
    (group,) = insights["definitions"].values()
    assert len(group["occurrences"]) == 3
    assert len({row["occurrence_id"] for row in group["occurrences"]}) == 3
    assert group["content_versions"] == group["campaign_records"] == 2
    assert len(insights["campaigns"]) == 2
    assert {item["url"] for item in insights["earliest_clearly_dated"]} == {
        BASE + "first",
        BASE + "second",
    }


def test_offer_boundaries_and_local_voucher_inheritance(source):
    path, db = source
    save(
        db,
        "december",
        page(
            "December 2026 Promotion",
            f"<p>{DEFINITION}</p>",
            "<h2>Voucher Terms & Conditions</h2>",
            f"<p>{FIXED}</p>",
            f"<p>{NEW} {DEFINITION}</p>",
            "<p>The £150 Gift Card is only available to eligible Gigaclear customers reactivating a Gigaclear broadband service.</p>",
            "<p>The £100 Gift Card is only available to customers who are not reactivating a broadband service.</p>",
        ),
    )
    timeline = eligibility_timeline(path)
    root, voucher, first, second = timeline["offer_scopes"]
    assert root["kind"] == "campaign"
    assert [row["waiting_state"] for row in (root, voucher, first, second)] == [
        "explicit",
        "explicit",
        "inherited",
        "inherited",
    ]
    for tier in (first, second):
        (wait,) = [
            item for item in tier["conditions"] if item["kind"] == "disconnection_wait"
        ]
        (shared,) = [
            item
            for item in voucher["conditions"]
            if item["kind"] == "disconnection_wait"
        ]
        assert wait["source_condition_id"] == shared["occurrence_id"]
        assert tier["period"]["scope_id"] == voucher["scope_id"]
    assert first["reactivation_placement"] == "embedded"
    assert second["reactivation_placement"] is None
    filtered = eligibility_timeline(
        path, TimelineFilters("2027-01-02", "2027-01", "inherited", "reactivation")
    )
    assert [row["scope_id"] for row in filtered["offer_scopes"]] == [first["scope_id"]]
    assert filtered["observations"] == timeline["observations"]
    assert (
        historical_insights(timeline)["scope_distribution"][
            "explicit_definition_occurrences"
        ]
        == 2
    )


def test_date_axes_month_precision_overlap_partial_and_undated(source):
    path, db = source
    for url, name, extra in (
        ("month", "December 2026 Promotion", ""),
        (
            "cross-year",
            "January 2027 Promotion",
            "<p>The offer will run from 15th December until 3rd January inclusive.</p>",
        ),
        (
            "overlap",
            "More December 2026 Offers",
            "<p>The offer will run from 28th December 2026 to 5th January 2027.</p>",
        ),
        (
            "partial",
            "Partial Promotion",
            "<p>The offer will run from 20th May to 2nd June.</p>",
        ),
        ("undated", "Undated Promotion", ""),
    ):
        save(db, url, page(name, f"<p>{DEFINITION}</p>", extra))
    save(
        db,
        "residential-terms-march-2022",
        page(
            "Gigaclear Residential Customer Terms and Conditions March 2022",
            "<p>March 2022</p>",
            "<p>These are the terms and conditions on which we supply your residential broadband services.</p>",
            "<p>Your order confirmation forms part of our contract with you.</p>",
            "<p>You can end this Contract by giving us one month's written notice. Your broadband service will end when your notice expires.</p>",
        ),
    )

    history = eligibility_timeline(path)
    rows = {row["url"].removeprefix(BASE): row for row in history["offer_scopes"]}
    (month,) = rows["month"]["dates"]
    assert (month["start"], month["end"], month["precision"]) == (
        "2026-12",
        None,
        "month",
    )
    cross = rows["cross-year"]["dates"][1]
    assert (cross["start"], cross["end"], cross["end_inclusivity"]) == (
        "2026-12-15",
        "2027-01-03",
        "inclusive",
    )
    assert cross["components"]["start"]["inferred"] == ["year"]
    assert cross["components"]["end"]["inferred"] == ["year"]
    assert "15th December until 3rd January inclusive" in cross["citation"]["excerpt"]
    (partial,) = rows["partial"]["dates"]
    assert partial["precision"] == "partial_day"
    assert partial["start"] is partial["end"] is None
    assert partial["components"]["start"] == {
        "day": 20,
        "month": 5,
        "year": None,
        "inferred": [],
    }
    assert rows["undated"]["dates"] == [] and rows["undated"]["period"] is None

    inferred = historical_insights(history)
    (exact,) = inferred["earliest_clearly_dated"]
    assert exact["url"] == BASE + "overlap"
    assert exact["dating"] == "exact_stated"
    assert {
        (row["url"], row["dating"])
        for row in inferred["possible_earlier_or_tied_candidates"]
    } == {
        (BASE + "cross-year", "inferred_or_partial"),
        (BASE + "month", "month_level"),
    }
    assert {
        row["url"]
        for row in inferred["supported_definition_scopes_without_dated_start"]
    } == {BASE + "partial", BASE + "undated"}
    filtered = eligibility_timeline(path, TimelineFilters("2027-01", "2027-01-03"))
    assert {row["url"] for row in filtered["offer_scopes"]} == {
        BASE + "cross-year",
        BASE + "overlap",
    }
    assert len(filtered["captures"]) > len(filtered["offer_scopes"])
    assert any(
        item["kind"] == "edition" and item["start"] == "2022-03"
        for term in history["dated_terms"]
        for item in term["dates"]
    )
    assert not any(
        row["url"].endswith("residential-terms-march-2022")
        for row in history["offer_scopes"]
    )


def test_earliest_excludes_contradictory_ranges_and_labels_context(source):
    path, db = source
    save(
        db,
        "contradiction",
        page(
            "January 2026 Promotion",
            f"<p>{DEFINITION}</p>",
            "<p>The offer will run from 12th January 2026 to 2nd January 2026.</p>",
        ),
    )
    save(
        db,
        "context",
        page(
            "February 2026 Promotion",
            "<p>The offer will run from 1st February 2026 to 28th February 2026.</p>",
            "<h2>Separate offer</h2>",
            f"<p>{DEFINITION}</p>",
        ),
    )
    save(
        db,
        "exact",
        page(
            "March 2026 Promotion",
            f"<p>{DEFINITION}</p>",
            "<p>The offer will run from 3rd March 2026 to 5th April.</p>",
        ),
    )
    insights = historical_insights(eligibility_timeline(path))
    (earliest,) = insights["earliest_clearly_dated"]
    assert earliest["url"] == BASE + "exact"
    assert earliest["dating"] == "exact_stated"
    assert earliest["date"]["components"]["end"]["inferred"] == ["year"]
    (excluded,) = insights["excluded_contradictory_ranges"]
    assert excluded["url"] == BASE + "contradiction"
    assert excluded["date"]["start"] > excluded["date"]["end"]
    (candidate,) = insights["possible_earlier_or_tied_candidates"]
    assert candidate["url"] == BASE + "context"
    assert candidate["dating"] == "parent_or_campaign_context"


def test_revision_structure_only_change_and_reversion_preserve_order(source):
    path, db = source
    original = page(
        "Example Campaign February 2026",
        "<h2>Separate offer</h2>",
        f"<p>{DEFINITION}</p>",
    )
    layout = original.replace(b"<h2>Separate offer</h2>", b"<p>Separate offer</p>")
    revised = layout.replace(b"60 days", b"90 days")
    for body in (original, layout, revised, original):
        save(db, "versions", body)
    # Check IDs express ingestion order even when a source clock moves backwards.
    db.execute("UPDATE checks SET checked='2020-01-01T00:00:00+00:00' WHERE id=3")
    db.commit()

    timeline = eligibility_timeline(path)
    observations = timeline["observations"]
    assert [item["check_id"] for item in observations] == [1, 2, 3, 4]
    assert (
        observations[0]["content_evidence_key"]
        == observations[1]["content_evidence_key"]
    )
    assert observations[0]["response_id"] != observations[1]["response_id"]
    assert observations[0]["response_id"] == observations[3]["response_id"]
    offers = timeline["offer_scopes"]
    assert len({row["response_id"] for row in offers}) == 3
    assert len({row["campaign_key"] for row in offers}) == 1
    assert len({row["offer_key"] for row in offers if row["kind"] == "campaign"}) == 1
    assert {row["kind"] for row in offers if row["waiting_state"] == "explicit"} == {
        "campaign",
        "section",
    }
    insights = historical_insights(timeline)
    assert len(insights["definitions"]) == 2
    assert insights["scope_distribution"]["campaign_records"] == 1
    assert insights["scope_distribution"]["explicit_definition_occurrences"] == 3


def test_missing_failed_invalid_and_sitemap_observations(source):
    path, db = source
    original = page("Example Campaign", f"<p>{DEFINITION}</p>")
    for name in ("digest", "missing", "invalid", "orphan"):
        save(db, name, original)
    save(
        db,
        SITEMAP,
        b"<urlset><url><loc>https://www.gigaclear.com/residential-terms-conditions/example</loc></url></urlset>",
    )

    def fail(_):
        raise ValueError("offline fixture failure")

    archive.check(db, BASE + "failed", "index", fail)
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("DELETE FROM structural_checks WHERE check_id IN (1, 2)")
    db.execute("DELETE FROM versions WHERE url=?", (BASE + "missing",))
    db.execute("UPDATE structural_checks SET snapshot_id=1 WHERE check_id=3")
    db.execute("DELETE FROM checks WHERE id=4")
    db.commit()

    result = eligibility_timeline(path)
    by_id = {row["check_id"]: row for row in result["observations"]}
    assert list(by_id) == [1, 2, 3, 5, 6]
    assert [row["observation_status"] for row in by_id.values()] == [
        "digest_only",
        "missing_or_unverified_evidence",
        "invalid_link",
        "digest_only",
        "failed_check",
    ]
    assert by_id[1]["html_structure"] == "not_recorded"
    assert by_id[5]["html_structure"] == "not_applicable_xml"
    assert all(row["response_id"] is None for row in by_id.values())
    assert any(row["url"] == BASE + "orphan" for row in result["captures"])
    assert {row["code"] for row in result["observation_issues"]} == {
        "structural_observation_missing_check",
        "structural_observation_url_mismatch",
        "observation_without_retained_content_version",
    }


def test_conflicting_definitions_reviewed_without_erasing_occurrences(source):
    path, db = source
    save(
        db,
        "conflict",
        page(
            "Offer January 2026",
            f"<p>{DEFINITION}</p>",
            f"<p>{DEFINITION.replace('at least', 'more than')}</p>",
        ),
    )
    save(
        db,
        "unsupported",
        page(
            "Another January 2026 Promotion",
            f"<p>{DEFINITION[:-1]} or if you moved house.</p>",
        ),
    )
    result = eligibility_timeline(path, TimelineFilters(condition_state="ambiguous"))
    assert len(result["offer_scopes"]) == 2
    assert {row["issues"][0]["code"] for row in result["offer_scopes"]} == {
        "conflicting_disconnection_waits",
        "unparsed_customer_definition",
    }
    insights = historical_insights(result)
    assert not insights["earliest_clearly_dated"]
    assert len(insights["definitions"]) == 2
    assert insights["scope_distribution"]["explicit_definition_occurrences"] == 2


def test_cli_exports_are_repeatable_and_read_only(source, capsys):
    path, db = source
    save(db, "example", page("July 2026 Promotion", f"<p>{DEFINITION}</p>"))
    capsys.readouterr()
    before = path.read_bytes()
    archive_args = ["--archive", str(path)]
    outputs = []
    for _ in range(2):
        assert (
            main([*archive_args, "--eligibility-timeline-json", "--from", "2026-07"])
            == 0
        )
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1]
    assert json.loads(outputs[0])["offer_scopes"][0]["waiting_state"] == "explicit"
    for flag, title in (
        ("--eligibility-timeline", "Historical eligibility timeline"),
        ("--eligibility-insights", "Historical eligibility insights"),
        ("--reactivation-history", "Property reactivation history"),
    ):
        assert main([*archive_args, flag]) == 0
        assert capsys.readouterr().out.startswith("# " + title)
    assert (
        main(
            [*archive_args, "--eligibility-timeline", "--from", "2027", "--to", "2026"]
        )
        == 1
    )
    assert "must be on or before" in capsys.readouterr().err
    assert path.read_bytes() == before
