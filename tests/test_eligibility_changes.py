"""Offline change history regressions using retained synthetic responses."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from gigaclear_watch import archive
from gigaclear_watch.analysis.cli import main
from gigaclear_watch.analysis.eligibility_changes import (
    ChangeFilters,
    eligibility_changes,
)
from gigaclear_watch.discovery import SITEMAP

BASE = "https://www.gigaclear.com/residential-terms-conditions/"
URL = BASE + "synthetic-monthly"
START = datetime(2027, 1, 1, tzinfo=UTC)
WAIT = (
    "You qualify as a New Customer if at least 60 days have passed since services at the "
    "relevant property—previously received by you or any member of your household—were disconnected."
)
AUDIENCE = "This Promotion is only available to new residential customers who place a qualifying order during the Promotion Period."
PHONE = "This offer is only available by telephone from the sales team for the selected addresses."


def page(*html):
    return (
        "<title>January 2026 Promotion | Gigaclear</title><main><h1>January 2026 Promotion</h1>"
        + "".join(html)
        + "</main>"
    ).encode()


def waits(*clauses):
    return page(f"<p>{AUDIENCE}</p>", *(f"<p>{clause}</p>" for clause in clauses))


def check(db, body, url=URL):
    def download(_):
        if body is None:
            raise ValueError("Fixture request failed")
        return body

    archive.check(db, url, "index", download)
    db.execute(
        "UPDATE checks SET checked=? WHERE id=(SELECT MAX(id) FROM checks)",
        (
            (
                START
                + timedelta(
                    days=db.execute("SELECT MAX(id) FROM checks").fetchone()[0] - 1
                )
            ).isoformat(),
        ),
    )
    db.commit()


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "archive.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        archive.initialise(db)
        yield path, db


def wait_delta(record):
    (change,) = [
        change
        for change in record["condition_changes"]
        if change["kind"] == "disconnection_wait"
    ]
    return change


@pytest.mark.parametrize(
    ("old", "new", "field", "before", "after"),
    [
        ("60 days", "90 days", "amount", 60, 90),
        ("60 days", "60 weeks", "unit", "day", "week"),
        ("at least", "more than", "comparator", "gte", "gt"),
        (
            "were disconnected",
            "were cancelled",
            "trigger",
            "prior_service_disconnected",
            "prior_service_cancelled",
        ),
        (
            "you or any member of your household",
            "you alone",
            "previous_recipient",
            "applicant_or_household_member",
            "applicant",
        ),
        (
            "the relevant property",
            "a previous property",
            "property_relation",
            "same_relevant_property",
            "previous_property",
        ),
    ],
)
def test_supported_waiting_field_change(source, old, new, field, before, after):
    path, db = source
    check(db, waits(WAIT))
    check(db, waits(WAIT.replace(old, new)))
    first, changed = eligibility_changes(path)["records"]
    assert first["categories"] == ["baseline"]
    assert changed["categories"] == [
        "representative_response_changed",
        "semantic_change",
    ]
    assert changed["before"]["check_id"] == first["after"]["check_id"]
    assert changed["comparison_window"] == {
        "last_comparable_at": "2027-01-01T00:00:00+00:00",
        "observed_by": "2027-01-02T00:00:00+00:00",
    }
    delta = wait_delta(changed)
    assert delta["changed_fields"] == {field: {"before": [before], "after": [after]}}
    assert delta["before_conditions"][0]["citations"][0]["evidence_key"]
    assert delta["after_conditions"][0]["citations"][0]["excerpt"]


def test_equivalent_punctuation_and_duplicate_addition_removal(source):
    path, db = source
    equivalent = WAIT.replace("—", ", ")
    for clauses in ((WAIT,), (equivalent,), (equivalent, equivalent), (equivalent,)):
        check(db, waits(*clauses))
    _, punctuation, added, removed = eligibility_changes(path)["records"]
    for record in (punctuation, added, removed):
        assert "non_semantic_change" in record["categories"]
        assert "semantic_change" not in record["categories"]
        assert wait_delta(record)["category"] == "equivalent_clause_edit"
        assert wait_delta(record)["changed_fields"] == {}
    assert not wait_delta(punctuation)["occurrence_count_changed"]
    assert len(wait_delta(added)["after_conditions"]) == 2
    assert len(wait_delta(removed)["before_conditions"]) == 2
    assert removed["representative_reverts_to"]["check_id"] == 2


@pytest.mark.parametrize(
    ("replacement", "state", "category", "reason"),
    [
        (
            "A new customer is a resident who qualifies when their occupation changes.",
            "ambiguous",
            "interpretation_uncertain",
            "unparsed_customer_definition",
        ),
        (
            None,
            "unspecified",
            "no_longer_stated",
            "waiting_definition_no_longer_supported",
        ),
    ],
)
def test_definition_replaced_without_a_determinate_wait(
    source, replacement, state, category, reason
):
    path, db = source
    check(db, waits(WAIT))
    check(db, waits(replacement) if replacement else waits())
    change = eligibility_changes(path)["records"][-1]
    waiting = wait_delta(change)
    assert waiting["category"] == category
    assert waiting["changed_fields"]["state"] == {
        "before": ["explicit"],
        "after": [state],
    }
    assert waiting["after_conditions"][0]["value"] is None
    assert reason in {issue["code"] for issue in change["review_reasons"]}
    assert "semantic_change" not in change["categories"]


def test_changed_conditions_and_restrictions_beyond_the_wait(source):
    path, db = source
    old = [
        f"<p>{AUDIENCE}</p>",
        "<p>Available at a ready for service connection point that has previously been installed with a Gigaclear connection.</p>",
        "<p>This offer is only available by telephone. Minimum 18-month contract applies.</p>",
        "<p>This Promotion cannot be used in conjunction with any other promotional offer.</p>",
    ]
    new = [
        "<p>This offer is only available to existing customers who are eligible to recontract.</p>",
        "<p>Available to customers in selected pre-order build areas at properties not previously connected to Gigaclear.</p>",
        "<p>To access this offer, enter an eligible postcode on gigaclear.com or place an order by calling. Minimum 24-month contract applies.</p>",
        "<p>This Promotion cannot be used in conjunction with any other promotional offer unless expressly stated by Gigaclear.</p>",
        "<p>This is available to eligible Gigaclear customers reactivating a residential broadband service.</p>",
    ]
    check(db, page(*old))
    check(db, page(*new))
    changed = eligibility_changes(path)["records"][-1]
    deltas = {item["kind"]: item for item in changed["condition_changes"]}
    assert {
        "customer_status",
        "property_connection",
        "property_serviceability",
        "sales_channel",
        "reactivation_status",
        "minimum_contract_term",
        "offer_restriction",
    } <= deltas.keys()
    assert (
        "previous_gigaclear_installation"
        in deltas["property_connection"]["changed_fields"]
    )
    assert (
        "selected_pre_order_area" in deltas["property_serviceability"]["changed_fields"]
    )
    assert deltas["sales_channel"]["changed_fields"]["channel"]["after"] == [
        "eligible_postcode_online_or_phone"
    ]
    assert deltas["minimum_contract_term"]["changed_fields"]["amount"] == {
        "before": [18],
        "after": [24],
    }
    assert deltas["offer_restriction"]["changed_fields"]["exception"]["after"] == [
        "express_authorisation"
    ]


def test_an_explicitly_removed_limit_is_evidence_of_a_value_change(source):
    path, db = source
    check(
        db,
        page(
            f"<p>{AUDIENCE}</p>",
            "<p>The offer applies to the first 2500 eligible customers only.</p>",
        ),
    )
    check(
        db, page(f"<p>{AUDIENCE}</p>", "<p>We have removed the allocation limit.</p>")
    )
    record = eligibility_changes(path)["records"][-1]
    (delta,) = record["condition_changes"]
    assert delta["kind"] == "allocation_limit"
    assert delta["category"] == "semantic_change"
    assert delta["after_conditions"][0]["value"] == {
        "cap": None,
        "change_stated": "removed",
    }


def section(label, clause=WAIT, rank=2):
    return f"<h{rank}>{label}</h{rank}><p>{clause}</p>"


def test_unique_reordered_sections_match_by_history_key(source):
    path, db = source
    alpha = section("Alpha")
    beta = section("Beta", WAIT.replace("60 days", "90 days"))
    check(db, page(alpha, beta))
    check(db, page(beta, alpha))
    check(db, page(beta, section("Alpha", WAIT.replace("60 days", "30 days"))))
    _, reorder, changed = eligibility_changes(path)["records"]
    assert reorder["categories"] == [
        "representative_response_changed",
        "non_semantic_change",
    ]
    assert reorder["condition_changes"] == reorder["scope_changes"] == []
    delta = wait_delta(changed)
    assert delta["match_basis"] == "history_key"
    assert delta["before_scope"]["label"] == delta["after_scope"]["label"] == "Alpha"


def test_repeated_reordered_sections_require_independent_evidence(source):
    path, db = source
    sixty = section("Separate offer")
    ninety = section("Separate offer", WAIT.replace("60 days", "90 days"))
    check(db, page(sixty, ninety))
    check(db, page(ninety, sixty))
    check(
        db,
        page(
            section("Separate offer", WAIT.replace("60 days", "120 days")),
            section("Separate offer", WAIT.replace("60 days", "150 days")),
        ),
    )
    _, reorder, unresolved = eligibility_changes(path)["records"]
    assert reorder["categories"] == [
        "representative_response_changed",
        "non_semantic_change",
    ]
    assert unresolved["categories"] == [
        "representative_response_changed",
        "uncertainty",
    ]
    assert unresolved["condition_changes"] == []
    (scope,) = unresolved["scope_changes"]
    assert scope["category"] == "scope_correspondence_uncertain"
    assert len(scope["before_scopes"]) == len(scope["after_scopes"]) == 2


def test_renamed_and_moved_section_needs_a_unique_shared_clause(source):
    path, db = source
    check(db, page(section("Express access"), f"<p>{PHONE}</p>"))
    check(
        db,
        page(
            "<h2>Orders</h2>",
            section("Fast access", WAIT.replace("60 days", "90 days"), rank=3),
            f"<p>{PHONE}</p>",
        ),
    )
    check(
        db,
        page(
            "<h2>Orders</h2>",
            section("Fast access Plus", WAIT.replace("60 days", "120 days"), rank=3),
        ),
    )
    _, moved, unresolved = eligibility_changes(path)["records"]
    paired = next(item for item in moved["scope_changes"] if "changes" in item)
    assert paired["changes"] == ["scope_renamed", "scope_moved"]
    assert paired["match_basis"] == "unique_shared_clause"
    assert paired["matching_citations"][0][0]["excerpt"] == PHONE
    assert wait_delta(moved)["changed_fields"]["amount"] == {
        "before": [60],
        "after": [90],
    }
    assert not unresolved["condition_changes"]
    assert (
        unresolved["scope_changes"][0]["category"] == "scope_correspondence_uncertain"
    )


def test_structure_only_change_can_reassign_a_clause(source):
    path, db = source
    first = page(section("Separate offer"))
    second = first.replace(b"<h2>Separate offer</h2>", b"<p>Separate offer</p>")
    check(db, first)
    check(db, second)
    _, changed = eligibility_changes(path)["records"]
    assert changed["before"]["content_digest"] == changed["after"]["content_digest"]
    assert changed["before"]["response_id"] != changed["after"]["response_id"]
    assert changed["categories"] == [
        "representative_response_changed",
        "scope_change",
        "uncertainty",
    ]
    assert not changed["condition_changes"]
    moved = [
        item
        for item in changed["scope_changes"]
        if item["category"] == "clause_scope_reassigned"
    ]
    assert {
        condition["kind"] for item in moved for condition in item["before_conditions"]
    } == {
        "customer_status",
        "disconnection_wait",
    }


def test_voucher_tiers_follow_the_local_inherited_definition(source):
    path, db = source
    for amount in (60, 90):
        check(
            db,
            page(
                f"<p>{WAIT}</p>",
                "<h2>Voucher Terms &amp; Conditions</h2>",
                f"<p>{AUDIENCE} {WAIT.replace('60 days', f'{amount} days')}</p>",
                "<p>The £150 Gift Card is only available to eligible Gigaclear customers reactivating a residential broadband service.</p>",
                "<p>The £100 Gift Card is only available to customers who are not reactivating a broadband service.</p>",
            ),
        )
    change = eligibility_changes(path)["records"][-1]
    waits = [
        item
        for item in change["condition_changes"]
        if item["kind"] == "disconnection_wait"
    ]
    assert len(waits) == 3
    source_delta = next(
        item for item in waits if item["after_scope"]["kind"] == "section"
    )
    for delta in waits:
        assert delta["changed_fields"] == {"amount": {"before": [60], "after": [90]}}
        if delta is not source_delta:
            assert delta["after_conditions"][0]["state"] == "inherited"
            assert (
                delta["after_conditions"][0]["source_condition_id"]
                == source_delta["after_conditions"][0]["occurrence_id"]
            )


def test_repeated_observations_and_repeated_reversions(source):
    path, db = source
    first, second = waits(WAIT), waits(WAIT.replace("60 days", "90 days"))
    first_reworded = waits(WAIT.replace("—", ", "))
    for body in (first, first, second, first_reworded, first, second, first, first):
        check(db, body)
    records = eligibility_changes(path)["records"]
    assert (
        records[1]["categories"] == records[7]["categories"] == ["repeated_equivalent"]
    )
    assert records[3]["representative_reverts_to"] is None
    assert records[3]["interpretation_reverts_to"]["check_id"] == 2
    assert records[4]["representative_reverts_to"]["check_id"] == 2
    assert records[4]["interpretation_reverts_to"] is None
    assert records[5]["representative_reverts_to"]["check_id"] == 3
    assert records[6]["representative_reverts_to"]["check_id"] == 5
    assert len({item["change_id"] for item in records}) == len(records)


def test_gaps_preserve_bounds_and_hold_no_scope_attribution(source):
    path, db = source
    first = waits(WAIT)
    for body in (
        first,
        first,
        None,
        first,
        first,
        first,
        waits(WAIT.replace("60 days", "90 days")),
    ):
        check(db, body)
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("DELETE FROM structural_checks WHERE check_id IN (2, 5)")
    db.execute("UPDATE structural_checks SET snapshot_id=999 WHERE check_id=4")
    db.execute("UPDATE checks SET digest=? WHERE id=5", ("0" * 64,))
    db.execute(
        "DELETE FROM checks WHERE id=6"
    )  # An orphan structural observation is a gap.
    db.commit()
    report = eligibility_changes(path)
    records = report["records"]
    assert [record["after"]["check_id"] for record in records] == list(range(1, 8))
    assert [record["gap_reason"] for record in records[1:6]] == [
        "digest_only",
        "failed_check",
        "invalid_link",
        "missing_or_unverified_evidence",
        "missing_check",
    ]
    assert all(
        row["after"]["response_id"] is None and not row["condition_changes"]
        for row in records[1:6]
    )
    change = records[-1]
    assert (
        "semantic_change" in change["categories"]
        and "uncertainty" in change["categories"]
    )
    assert change["gap_observations"] == [record["after"] for record in records[1:6]]
    assert change["comparison_window"] == {
        "last_comparable_at": "2027-01-01T00:00:00+00:00",
        "observed_by": "2027-01-07T00:00:00+00:00",
    }
    assert report["source_coverage"]["source_checks"] == 6
    assert report["source_coverage"]["categories"]["gap"] == 5


def test_legacy_digest_only_checks_and_xml_have_no_comparisons(source):
    path, db = source
    check(db, waits(WAIT))
    check(db, waits(WAIT.replace("60 days", "90 days")))
    check(db, f"<urlset><url><loc>{URL}</loc></url></urlset>".encode(), SITEMAP)
    db.execute("DROP TABLE structural_checks")
    db.execute("DROP TABLE structural_snapshots")
    db.commit()
    report = eligibility_changes(path)
    assert report["source_coverage"]["comparable_pairs"] == 0
    first, second, xml = report["records"]
    assert first["gap_reason"] == second["gap_reason"] == "digest_only"
    assert first["before"] is None and second["before"] is None
    assert not first["after"]["response_id"] and not second["after"]["response_id"]
    assert xml["categories"] == ["not_applicable"]


def test_a_changed_digest_may_select_the_same_representative(source):
    path, db = source
    first = waits(WAIT)
    second = first.replace(b"your household", b"your <span>household</span>")
    check(db, first)
    check(db, second)
    _, repeat = eligibility_changes(path)["records"]
    assert repeat["before"]["content_digest"] != repeat["after"]["content_digest"]
    assert repeat["before"]["response_id"] == repeat["after"]["response_id"]
    assert repeat["categories"] == ["repeated_equivalent"]


def test_distinct_urls_and_append_stable_event_ids(source):
    path, db = source
    check(db, waits(WAIT))
    check(db, waits(WAIT.replace("60 days", "90 days")), BASE + "unrelated")
    check(db, waits(WAIT.replace("60 days", "120 days")))
    before = eligibility_changes(path)["records"]
    assert [record["url"] for record in before] == [URL, BASE + "unrelated", URL]
    assert before[1]["categories"] == ["baseline"]
    assert before[2]["before"]["check_id"] == 1
    check(db, waits(WAIT), BASE + "unrelated")
    check(db, waits(WAIT))
    assert eligibility_changes(path)["records"][:3] == before


def test_check_order_survives_inverted_clocks_and_filters(source):
    path, db = source
    check(db, waits(WAIT))
    check(db, waits(WAIT.replace("60 days", "90 days")))
    db.execute("UPDATE checks SET checked='2026-12-31T15:00:00-08:00' WHERE id=2")
    db.commit()
    filtered = eligibility_changes(
        path, ChangeFilters(URL, "2026-12", "2026-12-31", "semantic_change", "required")
    )
    (change,) = filtered["records"]
    assert change["before"]["check_id"] == 1 and change["after"]["check_id"] == 2
    assert change["comparison_window"] is None
    assert {item["code"] for item in change["review_reasons"]} == {
        "uncertain_observation_timestamps"
    }


def test_cli_reports_and_deterministic_export(source, capsys):
    path, db = source
    check(db, waits(WAIT))
    check(db, waits(WAIT.replace("60 days", "90 days")))
    capsys.readouterr()
    before = path.read_bytes()
    archive_args = ["--archive", str(path)]
    outputs = []
    for _ in range(2):
        assert (
            main(
                [
                    *archive_args,
                    "--eligibility-changes-json",
                    "--from",
                    "2027-01-02",
                    "--url",
                    URL,
                    "--change-category",
                    "semantic_change",
                    "--review-status",
                    "clear",
                ]
            )
            == 0
        )
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1]
    (row,) = json.loads(outputs[0])["records"]
    assert row["before"]["check_id"] == 1
    assert row["after"]["check_id"] == 2
    assert main([*archive_args, "--eligibility-change-summary"]) == 0
    assert "1/1 comparable pairs | semantic change" in capsys.readouterr().out
    assert main([*archive_args, "--eligibility-changes"]) == 0
    assert "Changed fields | amount" in capsys.readouterr().out
    assert path.read_bytes() == before
