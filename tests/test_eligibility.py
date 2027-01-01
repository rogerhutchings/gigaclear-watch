"""GC-05a reviewed clause excerpts and eligibility integration regressions."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from gigaclear_watch import archive
from gigaclear_watch.analysis.cli import main
from gigaclear_watch.analysis.database import connect_read_only
from gigaclear_watch.analysis.eligibility import extract_eligibility
from gigaclear_watch.analysis.eligibility_report import eligibility_inventory
from gigaclear_watch.analysis.runner import rebuild_analysis

REVIEWED = json.loads(
    (Path(__file__).parent / "fixtures" / "reviewed_eligibility.json").read_text()
)
URL = "https://www.gigaclear.com/residential-terms-conditions/synthetic-eligibility"
SYNTHETIC = (
    "You qualify as a New Customer if at least 60 days have passed since services at the relevant "
    "property—previously received by you or any member of your household—were disconnected."
)
BASE_VALUE = {
    "amount": 60,
    "unit": "day",
    "comparator": "gte",
    "trigger": "prior_service_disconnected",
    "prior_service": "gigaclear_residential_service",
    "previous_recipient": "applicant_or_household_member",
    "property_relation": "same_relevant_property",
    "evaluation_point": None,
    "day_count_convention": None,
}


def extract(subject, fragment, category="monthly_campaign", title="Gigaclear offer"):
    parsed = BeautifulSoup("<main>" + fragment + "</main>", "html.parser")
    return extract_eligibility(
        parsed,
        body_key="body:" + hashlib.sha256(fragment.encode()).hexdigest(),
        evidence_key=subject,
        title=title,
        category=category,
    )


def reviewed(name):
    item = REVIEWED[name]
    return extract(
        item["url"] + "#" + item["content_digest"],
        "\n".join(item["excerpt_html"]),
        item["category"],
        item["title"],
    )


def conditions(result, kind, *, state=None, scope=None):
    return [
        c
        for c in result.conditions
        if c.kind == kind
        and (state is None or c.state == state)
        and (scope is None or c.scope_id == scope.scope_id)
    ]


def explicit_waits(result):
    return conditions(result, "disconnection_wait", state="explicit")


def scope_named(result, title):
    return next(scope for scope in result.scopes if scope.label == title)


def test_reviewed_definition_inventory():
    definitions = []
    versions = set()
    for name, item in REVIEWED.items():
        waits = explicit_waits(reviewed(name))
        assert len(waits) == item["reviewed_definitions"], name
        if waits:
            versions.add((item["url"], item["content_digest"]))
            definitions.extend(waits)
    assert len(definitions) == len({c.occurrence_id for c in definitions}) == 22
    assert len(versions) == 20
    assert len({c.semantic_key for c in definitions}) == 1
    assert all(c.value == BASE_VALUE for c in definitions)


def test_february_has_dated_offer_and_separate_existing_audience():
    result = reviewed("february")
    (rule,) = explicit_waits(result)
    campaign = next(scope for scope in result.scopes if scope.scope_id == rule.scope_id)
    window = next(date for date in campaign.dates if date["kind"] == "campaign_window")
    assert (window["start"], window["end"], window["basis"]) == (
        "2026-02-03",
        "2026-03-01",
        "explicit",
    )
    assert "at least 60 days" in rule.citations[0].excerpt
    assert any(
        c.subject == "existing_subscriber"
        and c.value["status"] == "within_minimum_term"
        for c in conditions(result, "customer_status")
    )


def test_march_duplicate_occurrences_have_distinct_anchors_and_scopes():
    result = reviewed("march-duplicate")
    first, second = explicit_waits(result)
    assert first.citations[0].excerpt == second.citations[0].excerpt
    assert first.citations[0].location != second.citations[0].location
    assert second.scope_id == scope_named(result, "Restarted offer terms").scope_id
    assert first.scope_id != second.scope_id
    assert first.semantic_key == second.semantic_key
    assert {issue.code for issue in result.issues} == {"unclear_section_boundary"}
    assert (
        explicit_waits(reviewed("exclusive-march"))[0].semantic_key
        == first.semantic_key
    )


def test_coming_soon_and_direct_mail_have_separate_60_day_order_windows():
    coming_soon = reviewed("coming-soon")
    mail = reviewed("launch-order-window")
    assert explicit_waits(coming_soon)[0].value == BASE_VALUE
    assert not explicit_waits(mail)
    assert conditions(mail, "disconnection_wait")[0].state == "unspecified"
    for result, trigger in (
        (coming_soon, "live_service_notification_email"),
        (mail, "direct_mail_information_date"),
    ):
        (timing,) = result.timings
        assert timing.kind == "order_window"
        assert timing.value["amount"] == 60
        assert timing.value["trigger"] == trigger


def test_dedicated_december_2025_has_property_conditions_and_unspecified_wait():
    result = reviewed("property-reactivation")
    (wait,) = conditions(result, "disconnection_wait")
    assert (wait.state, wait.value, wait.source_condition_id) == (
        "unspecified",
        None,
        None,
    )
    assert conditions(result, "property_connection")[0].value == {
        "previous_gigaclear_installation": True
    }
    assert conditions(result, "property_serviceability")[0].value["ready_for_service"]
    assert conditions(result, "sales_channel")[0].state == "unspecified"
    assert not result.issues


def test_july_has_separate_reactivation_scope_and_ambiguous_candidate():
    result = reviewed("july-2026")
    scope = scope_named(result, "Reactivation")
    general = explicit_waits(result)[0]
    (wait,) = conditions(result, "disconnection_wait", scope=scope)
    assert wait.state == "ambiguous" and wait.value is None
    assert wait.source_condition_id == general.occurrence_id
    assert wait.issue_id == result.issues[0].issue_id
    assert scope.dates[0]["start"] == "2026-07-08"
    assert scope.dates[0]["end"] == "2026-07-31"
    assert conditions(result, "sales_channel", scope=scope)[0].value == {
        "channel": "phone"
    }
    (term,) = conditions(result, "minimum_contract_term", scope=scope)
    assert term.value == {"amount": 18, "unit": "month"}


def test_december_reward_tiers_inherit_local_voucher_definition():
    result = reviewed("december-2026")
    general, shared = explicit_waits(result)
    voucher = scope_named(result, "Voucher Terms & Conditions")
    assert shared.scope_id == voucher.scope_id != general.scope_id
    assert voucher.dates[0]["end"] == "2027-01-03"
    assert voucher.dates[0]["start"] == "2026-12-08"
    assert result.issues[0].code == "unresolved_reward_reference"
    for label, reactivation in (
        ("The £150 Gift Card", True),
        ("The £100 Gift Card", False),
    ):
        tier = scope_named(result, label)
        assert tier.parent_scope_id == voucher.scope_id
        (wait,) = conditions(result, "disconnection_wait", scope=tier)
        assert wait.state == "inherited" and wait.value == BASE_VALUE
        assert wait.source_condition_id == shared.occurrence_id
        assert wait.citations[1] == shared.citations[0]
        assert (
            conditions(result, "reactivation_status", scope=tier)[0].value[
                "reactivation"
            ]
            is reactivation
        )
        assert conditions(result, "sales_channel", scope=tier)[0].value == {
            "channel": "eligible_postcode_online_or_phone",
        }
    assert {t.kind for t in result.timings} == {
        "activation_lead_time",
        "reward_retention",
        "reward_fulfilment",
        "reward_claim_deadline",
    }


def test_october_voucher_preserves_independent_window_and_fulfilment():
    result = reviewed("october-voucher")
    assert len(explicit_waits(result)) == 1
    (campaign,) = [scope for scope in result.scopes if scope.kind == "campaign"]
    assert any(
        d["start"] == "2026-10-01" and d["end"] == "2026-10-25" for d in campaign.dates
    )
    assert {(t.kind, t.value["amount"]) for t in result.timings} == {
        ("reward_retention", 40),
        ("reward_fulfilment", 40),
        ("reward_claim_deadline", 90),
    }
    assert len(conditions(result, "redemption_limit")) == 1


def test_flash_sale_previous_connection_exclusion_belongs_to_installation_only():
    result = reviewed("flash-sale")
    (rule,) = explicit_waits(result)
    installation = scope_named(result, "Free expert installation")
    assert rule.scope_id == installation.parent_scope_id
    (property_rule,) = conditions(result, "property_connection")
    assert property_rule.scope_id == installation.scope_id
    assert property_rule.value == {"previous_gigaclear_connection": False}
    assert conditions(result, "offer_restriction", scope=installation)[0].value[
        "restriction"
    ] == ("smart_wifi_nodes_required_for_free_installation")


@pytest.mark.parametrize(
    ("name", "start", "end", "start_time", "end_time"),
    [
        ("affiliate", "2026-07-23", "2026-07-28", "16.00 (BST)", "23.59 (BST)"),
        ("new-july-voucher", "2026-07-28", "2026-08-26", "12:00 (BST)", "20:00 (BST)"),
        ("bank-holiday", "2026-08-28", "2026-09-01", None, "23:59 (BST)"),
        ("score-a-deal", "2026-07-14", "2026-07-15", "5 o'clock", "20:00 (BST)"),
    ],
)
def test_campaign_times_preserve_day_and_original_clock_text(
    name, start, end, start_time, end_time
):
    result = reviewed(name)
    (window,) = [
        d
        for scope in result.scopes
        for d in scope.dates
        if d["kind"] == "campaign_window"
    ]
    assert (window["start"], window["end"]) == (start, end)
    assert (window["start_time_text"], window["end_time_text"]) == (
        start_time,
        end_time,
    )
    if name == "affiliate":
        assert conditions(result, "sales_channel")[0].value["channel"] == "affiliate"
    if name == "score-a-deal":
        assert window["start_time_precision"] == "ambiguous_hour"
        assert result.issues[0].code == "unclear_campaign_clock_time"


def test_price_match_distinguishes_gigaclear_applicant_from_competitor_customer():
    result = reviewed("price-match")
    statuses = conditions(result, "customer_status")
    assert {c.subject for c in statuses} == {"applicant", "competitor_customer"}
    assert conditions(result, "disconnection_wait")[0].state == "unspecified"
    (competitor,) = conditions(result, "competitor_serviceability")
    assert competitor.value == {
        "available_from_competitor": True,
        "evaluation_point": "claim",
    }
    july = reviewed("price-match-july")
    assert not conditions(july, "customer_status")
    assert any(
        c.value["restriction"] == "same_day_as_purchase"
        for c in conditions(july, "offer_restriction")
    )


@pytest.mark.parametrize("name", ["referral-original", "referral-2026"])
def test_referral_keeps_participant_roles_and_reward_clock(name):
    result = reviewed(name)
    referrer = scope_named(result, "Referrer")
    friend = scope_named(result, "Referred applicant")
    assert (
        conditions(result, "customer_status", scope=referrer)[0].subject == "referrer"
    )
    assert conditions(result, "customer_status", scope=friend)[0].value == {
        "status": "non_existing"
    }
    (service,) = conditions(result, "service_status", scope=referrer)
    assert service.value["pre_order"]
    assert service.value["open_order"] is (name == "referral-2026")
    assert conditions(result, "disconnection_wait")[0].subject == "referred_applicant"
    assert next(t for t in result.timings if t.kind == "reward_fulfilment").value[
        "amount"
    ] == (40 if name == "referral-2026" else 30)
    restrictions = {
        c.value["restriction"] for c in conditions(result, "offer_restriction")
    }
    assert ("excludes_in_contract_offer" in restrictions) is (name == "referral-2026")


def test_sports_club_timings_and_november_allocation_remain_scoped():
    club = reviewed("sports-club")
    (reward,) = club.timings
    assert reward.kind == "reward_fulfilment"
    assert (reward.value["amount"], reward.value["trigger"]) == (
        30,
        "customer_service_connected_and_live",
    )
    assert conditions(club, "disconnection_wait")[0].state == "unspecified"
    november = reviewed("november-amendment")
    assert {c.value["cap"] for c in conditions(november, "allocation_limit")} == {
        2500,
        None,
    }
    deadlines = [
        (s.kind, d["end_boundary"])
        for s in november.scopes
        for d in s.dates
        if d["kind"] == "campaign_deadline"
    ]
    assert ("benefit", "before") in deadlines and ("campaign", "by") in deadlines
    assert any(
        issue.code == "conflicting_allocation_wording" for issue in november.issues
    )


def test_prior_installation_alone_is_a_property_fact():
    result = extract(
        "evidence",
        (
            "<p>Available to new Gigaclear customers at a ready-for-service connection point "
            "that has previously been installed with a Gigaclear connection.</p>"
        ),
    )
    assert conditions(result, "property_connection")[0].value == {
        "previous_gigaclear_installation": True
    }
    assert not conditions(result, "reactivation_status")
    assert conditions(result, "disconnection_wait")[0].state == "unspecified"


def test_switching_proof_uses_order_confirmation_and_retains_other_provider():
    result = reviewed("january-2027")
    credit = scope_named(result, "Bill credit")
    (wait,) = conditions(result, "disconnection_wait", scope=credit)
    assert wait.state == "ambiguous" and wait.value is None
    (remaining,) = conditions(result, "switching_contract_remaining", scope=credit)
    assert (remaining.value["minimum"], remaining.value["maximum"]) == (1, 12)
    assert remaining.value["provider"] == "existing_other_provider"
    (proof,) = [t for t in result.timings if t.kind == "switching_proof_deadline"]
    assert proof.scope_id == credit.scope_id
    assert proof.value["amount"] == 2
    assert proof.value["trigger"] == "order_confirmation_date"
    assert (
        reviewed("switching-guidance").issues[0].code
        == "conflicting_switching_threshold"
    )
    assert any(d["start"] == "2027-01" for scope in result.scopes for d in scope.dates)


def test_unrelated_notice_and_renewal_durations_do_not_create_a_wait():
    contract = reviewed("contract")
    assert not contract.conditions and any(
        t.kind == "notice_period" for t in contract.timings
    )
    assert any(
        d["kind"] == "edition" and d["precision"] == "month"
        for scope in contract.scopes
        for d in scope.dates
    )
    recontract = reviewed("recontract")
    assert conditions(recontract, "recontract_status")[0].value == {
        "status": "out_of_contract_at_recontract"
    }
    assert not conditions(recontract, "disconnection_wait")
    assert {(t.kind, t.value["amount"]) for t in recontract.timings} == {
        ("reward_retention", 21),
        ("reward_fulfilment", 21),
        ("reward_claim_deadline", 90),
    }


@pytest.mark.parametrize(
    ("old", "new", "field", "expected"),
    [
        ("at least", "more than", "comparator", "gt"),
        ("60 days", "3 months", "amount", 3),
        ("60 days", "60 weeks", "unit", "week"),
        (
            "you or any member of your household",
            "you alone",
            "previous_recipient",
            "applicant",
        ),
        (
            "you or any member of your household",
            "any member of your household",
            "previous_recipient",
            "household_member",
        ),
        ("the relevant property", "any property", "property_relation", "any_property"),
        ("were disconnected", "were cancelled", "trigger", "prior_service_cancelled"),
    ],
)
def test_changed_definition_fields_change_the_semantic_group(old, new, field, expected):
    baseline, variant = [
        explicit_waits(extract("evidence", f"<p>{clause}</p>"))[0]
        for clause in (SYNTHETIC, SYNTHETIC.replace(old, new))
    ]
    assert variant.value[field] == expected
    assert variant.semantic_key != baseline.semantic_key
    assert variant.occurrence_id != baseline.occurrence_id


def test_unsafe_definition_and_plain_heading_do_not_adopt_sibling_wait():
    body = f"""<h1>Example promotion</h1><p>{SYNTHETIC}</p>
    <h2>Second promotion</h2><p>Offer available to new Gigaclear customers.</p>
    <h2>Third promotion</h2><p>You qualify as a New Customer if you match our internal register.</p>"""
    result = extract("evidence", body)
    second, third = [
        scope_named(result, f"{number} promotion") for number in ("Second", "Third")
    ]
    assert (
        conditions(result, "disconnection_wait", scope=second)[0].state == "unspecified"
    )
    assert conditions(result, "disconnection_wait", scope=third)[0].state == "ambiguous"
    assert result.issues[0].code == "unparsed_customer_definition"


def make_archive(path, responses):
    with closing(sqlite3.connect(path)) as db:
        archive.initialise(db)
        for url, body in responses:
            archive.check(db, url, "index", lambda _, body=body: body)


def archive_body(section_tag="h2"):
    return (
        f"<title>Gigaclear example</title><main><h1>Example promotion</h1>"
        f"<{section_tag}>Further offer</{section_tag}><p>{SYNTHETIC}</p></main>"
    ).encode()


def test_read_only_dedup_and_structure_only_scope_change(tmp_path, capsys):
    source = tmp_path / "archive.sqlite3"
    copy = tmp_path / "copy.sqlite3"
    output = tmp_path / "analysis.sqlite3"
    # The normalized text is identical. One layout puts the clause under a heading.
    page_a, page_b = archive_body(), archive_body("p")
    make_archive(
        source, [(URL, page_a), (URL, page_a), (URL, page_b), (URL + "-other", page_a)]
    )
    before = source.read_bytes()
    copy.write_bytes(before)
    result = eligibility_inventory(source)
    assert eligibility_inventory(copy) == result
    assert source.read_bytes() == before
    assert result["coverage"]["explicit_definitions"] == 3
    assert result["coverage"]["definition_semantic_groups"] == 1
    assert result["coverage"]["deduplicated_verified_records"] == 2
    results = [r for r in result["results"] if r["url"] == URL]
    assert {len(r["evidence"]) for r in results} == {1, 2}
    scopes = {
        next(
            s["kind"]
            for s in r["scopes"]
            if s["scope_id"] == r["conditions"][0]["scope_id"]
        )
        for r in results
    }
    assert scopes == {"campaign", "section"}
    assert len({r["conditions"][0]["occurrence_id"] for r in result["results"]}) == 3
    rebuild_analysis(source, output)
    with closing(connect_read_only(output)) as db:
        expected = {key for (key,) in db.execute("SELECT evidence_key FROM evidence")}
    assert {
        e["evidence_key"] for r in result["results"] for e in r["evidence"]
    } == expected
    capsys.readouterr()
    assert main(["--archive", str(source), "--eligibility-json"]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(json.dumps(result))
    assert main(["--archive", str(source), "--explain-eligibility", URL]) == 0
    assert "Eligibility [explicit] disconnection_wait" in capsys.readouterr().out
    assert main(["--archive", str(source), "--eligibility"]) == 0
    assert "Verified records deduplicated: 2" in capsys.readouterr().out


def test_empty_completed_unavailable_and_unsupported_are_distinct(tmp_path):
    source = tmp_path / "archive.sqlite3"
    plain = (
        b"<title>Gigaclear guide</title><main>" + b"General text. " * 12 + b"</main>"
    )
    make_archive(
        source,
        [
            (URL, plain),
            (URL + "-bad", archive_body()),
            (URL + "-other", archive_body()),
            (URL + "-other", archive_body("p")),
        ],
    )
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE versions SET raw_gzip=NULL WHERE url=?", (URL + "-bad",))
        db.execute(
            "UPDATE structural_snapshots SET fingerprint_version=2 WHERE url=?",
            (URL + "-other",),
        )
        db.commit()
    result = eligibility_inventory(source)
    assert result["coverage"]["result_outcomes"] == {
        "completed": 2,
        "not_substantive": 0,
        "unsupported": 1,
        "unavailable": 2,
    }
    assert result["coverage"]["completed_without_conditions"] == 1
    assert result["coverage"]["explicit_definitions"] == 1


@pytest.mark.parametrize("punctuation", ["—", " - ", ", ", " "])
def test_supported_definition_punctuation_preserves_meaning(punctuation):
    before = SYNTHETIC.replace("—", punctuation)
    (wait,) = explicit_waits(extract("evidence", f"<p>{before}</p>"))
    assert wait.value == BASE_VALUE
    assert wait.citations[0].excerpt in before


@pytest.mark.parametrize(
    ("fragment", "evidence"),
    [
        (
            f"<p>{SYNTHETIC.replace('You qualify', 'You do not qualify')}</p>",
            "do not qualify",
        ),
        (
            f"<p>{SYNTHETIC.replace('if at least', 'if it is not the case that at least')}</p>",
            "not the case",
        ),
        (
            f"<p>{SYNTHETIC[:-1]} or if you've moved house.</p>",
            "or if you've moved house",
        ),
        (
            f"<p>{SYNTHETIC[:-1]} and you have no outstanding balance.</p>",
            "outstanding balance",
        ),
        (
            f"<p>{SYNTHETIC[:-1]}; this excludes households with a previous voucher.</p>",
            "previous voucher",
        ),
        (
            f"<p>{SYNTHETIC} This excludes applicants with open orders.</p>",
            "open orders",
        ),
        (
            f"<p>Applicants must live in the UK. {SYNTHETIC}</p>",
            "Applicants must live in the UK",
        ),
        (
            "<p>A new customer is someone without a previous account at any address.</p>",
            "without a previous account",
        ),
        (
            "<p>You'll be deemed to be a new customer once your former contract expires.</p>",
            "former contract expires",
        ),
        (
            "<h2>Definition of a new customer</h2><p>Any resident who has never signed up.</p>",
            "never signed up",
        ),
    ],
)
def test_complex_and_unfamiliar_definitions_require_review(fragment, evidence):
    result = extract("evidence", fragment)
    (condition,) = conditions(result, "disconnection_wait")
    (issue,) = result.issues
    assert (condition.state, condition.value, condition.semantic_key) == (
        "ambiguous",
        None,
        None,
    )
    assert condition.issue_id == issue.issue_id
    assert issue.code == "unparsed_customer_definition"
    assert any(evidence in citation.excerpt for citation in condition.citations)
    assert condition.citations == issue.citations


@pytest.mark.parametrize(
    ("fragment", "tail"),
    [
        (
            f"<p>{SYNTHETIC}</p><p>Alternatively, you can apply after moving.</p>",
            "after moving",
        ),
        (
            f"<p>{SYNTHETIC}</p><p>Applicants must also have no overdue balance.</p>",
            "no overdue balance",
        ),
        (
            f"<p>{SYNTHETIC}</p><p>Unless you previously claimed a voucher.</p>",
            "claimed a voucher",
        ),
        (
            f"<p>{SYNTHETIC.replace('were disconnected.', '</p><p>were disconnected.')}</p>",
            "were disconnected",
        ),
        (
            f"<p>{SYNTHETIC.replace('a New Customer', 'a</p><p>New Customer')}</p>",
            "New Customer if",
        ),
    ],
)
def test_definition_continuations_keep_all_relevant_blocks(fragment, tail):
    result = extract("evidence", fragment)
    (wait,) = conditions(result, "disconnection_wait")
    assert (wait.state, wait.value, wait.semantic_key) == ("ambiguous", None, None)
    assert len(wait.citations) == 2
    assert tail in wait.citations[1].excerpt
    assert wait.citations[0].location != wait.citations[1].location


def test_independent_section_does_not_continue_definition():
    result = extract(
        "evidence",
        f"<p>{SYNTHETIC}</p><h2>Separate offer</h2><p>Unless you order online, call Sales.</p>",
    )
    assert explicit_waits(result)[0].value == BASE_VALUE


def test_observation_attribution_structure_repeat_reversion_and_failed_check(tmp_path):
    path = tmp_path / "observations.sqlite3"
    first, changed = archive_body(), archive_body("p")
    repeated = changed.replace(b"</main>", b"<!-- Different response bytes. --></main>")
    make_archive(path, [(URL, body) for body in (first, changed, repeated, first)])

    def fail(_):
        raise ValueError("Synthetic failed check")

    with closing(sqlite3.connect(path)) as db:
        archive.check(db, URL, "index", fail)
    inventory = eligibility_inventory(path)
    assert inventory["observation_issues"] == []
    assert len(inventory["results"]) == 2
    initial, change, repeat, reversion, failed = inventory["observations"]
    assert [row["check_id"] for row in inventory["observations"]] == [1, 2, 3, 4, 5]
    assert [row["check_status"] for row in inventory["observations"]] == [
        "new",
        "unchanged",
        "unchanged",
        "unchanged",
        "error",
    ]
    assert [row["structural_changed"] for row in inventory["observations"]] == [
        None,
        1,
        0,
        1,
        None,
    ]
    assert (
        len(
            {
                row["content_evidence_key"]
                for row in (initial, change, repeat, reversion)
            }
        )
        == 1
    )
    assert initial["response_id"] == reversion["response_id"]
    assert change["response_id"] == repeat["response_id"] != initial["response_id"]
    assert change["structural_evidence_key"] == repeat["structural_evidence_key"]
    assert initial["structural_evidence_key"] == reversion["structural_evidence_key"]
    by_response = {row["response_id"]: row for row in inventory["results"]}
    for observation, body, scope_kind in (
        (initial, first, "section"),
        (repeat, changed, "campaign"),
    ):
        assert observation["structure_status"] == "observed"
        assert observation["response_basis"] == "representative_snapshot_body"
        result = by_response[observation["response_id"]]
        assert {record["raw_sha256"] for record in result["evidence"]} == {
            hashlib.sha256(body).hexdigest()
        }
        wait = next(
            condition
            for condition in result["conditions"]
            if condition["kind"] == "disconnection_wait"
        )
        assert (
            next(
                scope["kind"]
                for scope in result["scopes"]
                if scope["scope_id"] == wait["scope_id"]
            )
            == scope_kind
        )
    assert failed["structure_status"] == "not_applicable"
    assert failed["content_evidence_key"] is None and failed["response_id"] is None


def test_legacy_digest_observations_keep_structure_unknown(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    make_archive(path, [(URL, archive_body()), (URL, archive_body())])
    with closing(sqlite3.connect(path)) as db:
        db.execute("DROP TABLE structural_checks")
        db.execute("DROP TABLE structural_snapshots")
        db.commit()
    inventory = eligibility_inventory(path)
    (result,) = inventory["results"]
    for row in inventory["observations"]:
        assert row["content_basis"] == "content_digest"
        assert row["content_evidence_key"] == result["evidence"][0]["evidence_key"]
        assert row["structure_status"] == "not_recorded"
        assert row["structural_evidence_key"] is None and row["response_id"] is None
    assert inventory["observation_issues"] == []


@pytest.mark.parametrize(
    ("sql", "reason", "has_observation"),
    [
        (
            "UPDATE structural_checks SET snapshot_id=2 WHERE check_id=1",
            "url_mismatch",
            True,
        ),
        ("DELETE FROM structural_snapshots WHERE id=1", "missing_snapshot", True),
        ("DELETE FROM checks WHERE id=1", "missing_check", False),
        (
            "UPDATE checks SET status='error', digest=NULL WHERE id=1",
            "unsuccessful_check",
            True,
        ),
    ],
)
def test_invalid_structural_link_is_reported_without_attribution(
    tmp_path, sql, reason, has_observation
):
    path = tmp_path / "bad-link.sqlite3"
    make_archive(path, [(URL, archive_body()), (URL + "-other", archive_body())])
    with closing(sqlite3.connect(path)) as db:
        db.execute(sql)
        db.commit()
    inventory = eligibility_inventory(path)
    (issue,) = inventory["observation_issues"]
    assert issue["check_id"] == 1
    assert issue["code"] == "structural_observation_" + reason
    by_id = {row["check_id"]: row for row in inventory["observations"]}
    assert by_id[2]["structure_status"] == "observed"
    assert (1 in by_id) is has_observation
    if has_observation:
        first = by_id[1]
        assert first["structure_status"] == "invalid_link"
        assert first["structural_evidence_key"] is None and first["response_id"] is None
        assert (first["content_evidence_key"] is None) is (
            reason == "unsuccessful_check"
        )


def test_distinct_digest_can_use_same_representative_snapshot(tmp_path):
    path = tmp_path / "shared-snapshot.sqlite3"
    original = archive_body()
    variant = original.replace(b"your household", b"your <span>household</span>")
    make_archive(path, [(URL, original), (URL, variant)])
    inventory = eligibility_inventory(path)
    (first, second) = inventory["observations"]
    assert not inventory["observation_issues"]
    assert first["content_evidence_key"] != second["content_evidence_key"]
    assert first["structural_evidence_key"] == second["structural_evidence_key"]
    assert first["response_id"] == second["response_id"]
    variant_result = next(
        result
        for result in inventory["results"]
        if result["evidence"][0]["raw_sha256"] == hashlib.sha256(variant).hexdigest()
    )
    assert variant_result["response_id"] != second["response_id"]
    assert second["response_basis"] == "representative_snapshot_body"


def test_unverified_structural_body_preserves_digest_without_attributing_response(
    tmp_path,
):
    path = tmp_path / "unverified-snapshot.sqlite3"
    make_archive(path, [(URL, archive_body())])
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE structural_snapshots SET fingerprint=?", ("0" * 64,))
        db.commit()
    inventory = eligibility_inventory(path)
    (row,) = inventory["observations"]
    assert row["structure_status"] == "unverified_snapshot"
    assert row["content_evidence_key"] is not None
    assert row["structural_evidence_key"] is not None
    assert row["response_id"] is None and row["response_basis"] is None
    assert (
        inventory["observation_issues"][0]["code"]
        == "structural_observation_unverified_snapshot"
    )
