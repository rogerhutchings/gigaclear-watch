"""Text and JSON reports for the historical eligibility model."""

import json
from collections import Counter

from .eligibility_insights import historical_insights
from .eligibility_timeline import (
    DEFINITION,
    WAIT_STATES,
    eligibility_timeline,
    offer_dates,
)


def _words(value):
    return value.replace("_", " ")


def _value(value):
    if value is None:
        return "No determinate value in this scope"
    return ", ".join(
        f"{_words(key)} = {_words(str(item))}"
        for key, item in value.items()
        if item is not None
    )


def _wait(value):
    if value is None:
        return "No determinate disconnection interval"
    comparator = {
        "gte": "at least",
        "gt": "more than",
        "lte": "at most",
        "lt": "less than",
    }[value["comparator"]]
    unit = value["unit"] + ("s" if value["amount"] != 1 else "")
    event = value["trigger"].removeprefix("prior_service_")
    recipient = {
        "applicant": "the applicant",
        "household_member": "a household member",
        "applicant_or_household_member": "the applicant or a household member",
    }[value["previous_recipient"]]
    property_text = {
        "same_relevant_property": "the same relevant property",
        "previous_property": "a previous property",
        "any_property": "any property",
    }[value["property_relation"]]
    return (
        f"{comparator} {value['amount']} {unit} since prior Gigaclear residential service "
        f"was {event} at {property_text}, previously received by {recipient}"
    )


def _citation(citation, *, wording=False):
    locator = f"{citation['evidence_key']} {citation['location']}@{citation['start']}"
    return f"“{citation['excerpt']}” [{locator}]" if wording else locator


def _date(item):
    start, end = item["start"], item["end"]
    if start and end:
        calendar = f"{start} to {end}"
    else:
        calendar = start or end or "unresolved calendar date"
    inferred = list(item.get("inferred_components", ()))
    inferred.extend(
        f"{side}.{component}"
        for side, values in item.get("components", {}).items()
        for component in values["inferred"]
    )
    notes = [_words(item["precision"]), _words(item["basis"])]
    if inferred:
        notes.append("inferred " + ", ".join(inferred))
    if boundary := item.get("end_boundary"):
        notes.append(f"end wording {_words(boundary)}")
    if "ambiguous_hour" in (
        item.get("start_time_precision"),
        item.get("end_time_precision"),
    ):
        notes.append("unclear clock hour")
    return (
        f"{_words(item['kind'])} | {calendar} ({', '.join(notes)}) | "
        f"{_citation(item['citation'], wording=True)}"
    )


def _reference(row):
    name = row.get("campaign_name") or row["title"] or row["url"]
    label = row["label"]
    return name if row["kind"] == "campaign" or label == name else f"{name} / {label}"


def _scope(row, *, offer=True):
    label = _reference(row)
    if offer:
        print(f"\n### {label} [{', '.join(map(_words, row['offer_types']))}]")
    else:
        print(f"\n### {label}")
    print(f"  {row['url']}")
    print(f"  Anchor | {_citation(row['anchor'])}")
    if offer:
        print(f"  Disconnection wait | {_words(row['waiting_state'])}")
    for item in row["dates"]:
        print(f"  {_date(item)}")
    period = row["period"]
    if offer and period and period["scope_id"] != row["scope_id"]:
        for item in period["dates"]:
            print(f"  Parent or campaign dating context | {_date(item)}")
    elif offer and not period and not row["dates"]:
        print("  Period | undated in the retained wording")
    if offer and row["kind"] != "campaign":
        for item in row["campaign_dates"]:
            if not period or item not in period["dates"]:
                print(f"  Campaign dating context | {_date(item)}")
    for heading, items in (
        ("Condition", row["conditions"]),
        ("Timing", row["timings"]),
    ):
        for condition in items:
            wait = condition["kind"] == DEFINITION
            value = _wait(condition["value"]) if wait else _value(condition["value"])
            if wait and condition["state"] == "unspecified":
                value = "No interval stated in the extracted evidence"
            print(
                f"  {heading} [{condition['state']}] {_words(condition['kind'])} "
                f"({_words(condition['subject'])}) | {value}"
            )
            for citation in condition["citations"]:
                print(f"    {_citation(citation, wording=wait)}")
            if source := condition["source_condition_id"]:
                print(f"    Linked clause | {source}")
    for issue in row["issues"]:
        print(f"  Review [{_words(issue['code'])}] {issue['detail']}")
        for citation in issue["citations"]:
            print(f"    {_citation(citation, wording=True)}")


def _coverage(timeline):
    coverage = timeline["source_coverage"]
    print("\n## Archive coverage")
    print(f"  {coverage['distinct_urls']} source URLs")
    for kind, count in sorted(coverage["retained_evidence"].items()):
        verified = coverage["verified_evidence"].get(kind, 0)
        print(f"  {verified}/{count} {_words(kind)} evidence records verified")
    outcomes = coverage["result_outcomes"]
    total = sum(outcomes.values())
    for outcome, count in outcomes.items():
        print(f"  {count}/{total} inventory results {_words(outcome)}")
    print(
        f"  {coverage['completed_with_conditions']}/{outcomes['completed']} completed "
        "response results with extracted conditions"
    )
    print(
        f"  {coverage['results_with_review_issues']}/{total} inventory results "
        "with interpretation review issues"
    )
    observations = timeline["observation_coverage"]
    for row in observations["by_status"]:
        structure = row["html_structure"]
        if structure == "not_recorded":
            structure = "HTML comparison gap"
        else:
            structure = _words(structure)
        print(
            f"  {row['checks']}/{observations['source_checks']} source checks "
            f"| {_words(row['status'])} | {structure}"
        )
    print(f"  {len(timeline['observation_issues'])} observation issue records")
    print(
        "  Archive coverage includes all source records, independent of offer filters."
    )


def _provenance(timeline, urls=None):
    print("\n## Retained archive captures (capture time)")
    for row in timeline["captures"]:
        if urls is not None and row["url"] not in urls:
            continue
        print(
            f"  {row['captured_at']} | {_words(row['kind'])} | {row['verification_status']} | {row['url']}"
        )
        print(f"    {row['evidence_key']}")
        if row["response_id"]:
            print(f"    Response | {row['response_id']}")
        if row["detail"]:
            print(f"    {row['detail']}")

    print("\n## Source observations (original check order)")
    for row in timeline["observations"]:
        if urls is not None and row["url"] not in urls:
            continue
        print(
            f"  #{row['check_id']} | {row['observed_at']} | {row['check_status']} "
            f"| {_words(row['observation_status'])} | HTML {_words(row['html_structure'])} "
            f"| {row['url']}"
        )
        if row["content_digest"]:
            print(
                f"    Digest | {row['content_digest']} | {row['content_evidence_key'] or 'no retained version'}"
            )
        if row["structural_evidence_key"]:
            changed = {
                None: "no comparable baseline recorded",
                0: "unchanged",
                1: "changed",
            }
            print(
                f"    Snapshot #{row['linked_snapshot_id']} | "
                f"{changed.get(row['structural_changed'], row['structural_changed'])} | "
                f"{row['structural_evidence_key']}"
            )
        if row["response_id"]:
            print(f"    Representative snapshot response | {row['response_id']}")
    for issue in timeline["observation_issues"]:
        if urls is None or issue["url"] in urls:
            print(f"  Observation review [{issue['code']}] {issue['detail']}")
    for result in timeline["unavailable_responses"]:
        if urls is None or result["url"] in urls:
            print(
                f"  Source review [{result['outcome']}] {result['url']} | {result['detail']}"
            )


def _waiting_distribution(row):
    print(
        f"  {row['campaign_records_with_explicit_definition']}/{row['campaign_records']} "
        "campaign records and "
        f"{row['offer_scopes_with_explicit_definition']}/{row['offer_scopes']} "
        "offer scopes contain explicit definition wording."
    )
    for state, count in row["scope_versions_by_waiting_state"].items():
        print(
            f"  {count}/{row['scope_versions']} retained scope versions | {_words(state)}"
        )


def _reactivation(timeline, insights, *, detailed):
    print("\n## Property reactivation")
    total = insights["reactivation"]["distribution"]["offer_scopes"]
    for placement, counts in insights["reactivation"]["by_placement"].items():
        print(
            f"\n{placement.capitalize()} | {counts['offer_scopes']}/{total} distinct reactivation scopes"
        )
        for state in WAIT_STATES[:-1]:
            count = counts["scope_versions_by_waiting_state"][state]
            print(
                f"  {count}/{counts['scope_versions']} reactivation scope versions | {_words(state)}"
            )
    relevant = []
    for row in timeline["offer_scopes"]:
        if row["reactivation_placement"]:
            relevant.append(row)
            if detailed:
                _scope(row)
            else:
                print(
                    f"  {_reference(row)} | {row['reactivation_placement']} | "
                    f"{row['waiting_state']} | {_citation(row['anchor'])}"
                )
    for row in timeline["offer_scopes"]:
        for timing in row["timings"]:
            if timing["kind"] == "activation_lead_time":
                print(
                    f"  Related activation lead time | {_reference(row)} | {_value(timing['value'])} "
                    f"| {_citation(timing['citations'][0], wording=True)}"
                )
                relevant.append(row)
    if detailed:
        _provenance(timeline, {row["url"] for row in relevant})


def _insights(timeline, insights):
    offers = timeline["offer_scopes"]
    distribution = insights["scope_distribution"]
    print("\n## Earliest exact stated campaign evidence")
    earliest = insights["earliest_clearly_dated"]
    if not earliest:
        print(
            "  No supported example with an exact, locally stated campaign start in this selection."
        )
    for row in earliest:
        print(f"  {_reference(row)} | {_date(row['date'])}")
        for citation in row["definitions"]:
            print(f"    Definition | {_citation(citation, wording=True)}")
    if earliest:
        print("  The archive leaves the date of any company-wide adoption unknown.")
    if len({row["campaign_key"] for row in earliest}) > 1:
        print("  More than one campaign has the same earliest stated start.")
    for row in insights["possible_earlier_or_tied_candidates"]:
        print(
            f"  Possible earlier or tied candidate ({_words(row['dating'])}) | {_reference(row)} | {_date(row['date'])}"
        )
        for citation in row["definitions"]:
            print(f"    Definition | {_citation(citation, wording=True)}")
    for row in insights["excluded_contradictory_ranges"]:
        print(
            f"  Excluded contradictory range | {_reference(row)} | {_date(row['date'])}"
        )
    for row in insights["supported_definition_scopes_without_dated_start"]:
        print(
            f"  Supported definition without a usable dated start | {_reference(row)} | {_citation(row['anchor'])}"
        )

    print("\n## Retained disconnection definitions")
    definitions = insights["definitions"]
    occurrences = sum(len(group["occurrences"]) for group in definitions.values())
    counts = Counter(
        "dated"
        if offer_dates(row)
        and any(item["start"] or item["end"] for item in offer_dates(row))
        else "undated or unresolved"
        for row in offers
    )
    total_content = timeline["source_coverage"]["verified_evidence"].get(
        "content_version", 0
    )
    group_label = "group" if len(definitions) == 1 else "groups"
    print(
        f"  {len(definitions)} semantic {group_label} across {occurrences} explicit clause occurrences in this selection."
    )
    print(
        f"  {insights['content_versions_with_explicit_definitions']}/{total_content} verified source content "
        "versions contain selected explicit clauses."
    )
    for label, count in sorted(counts.items()):
        print(f"  {count}/{len(offers)} selected scope versions | {label}")
    _waiting_distribution(distribution)
    for group in definitions.values():
        print(f"\n  {_wait(group['value'])}")
        print(
            f"  {len(group['occurrences'])}/{occurrences} explicit occurrences, "
            f"{group['campaign_records']}/{distribution['campaign_records']} campaign records"
        )
        for wording in group["wording"]:
            print(f"    Wording | “{wording}”")
            for row in group["occurrences"]:
                if row["citation"]["excerpt"] == wording:
                    print(f"      {_reference(row)} | {_citation(row['citation'])}")
    print("\n## Distribution by offer type")
    print(
        "  A scope can contribute to multiple types, such as a voucher for reactivation."
    )
    for offer_type, row in insights["offer_types"].items():
        print(f"\n{_words(offer_type).capitalize()}")
        _waiting_distribution(row)
        print(
            f"  {row['explicit_definition_occurrences']}/{occurrences} selected explicit clause occurrences"
        )

    print("\n## New-customer requirements with no stated wait")
    unspecified = insights["new_customer_scopes_without_stated_wait"]
    campaigns = {row["campaign_key"] for row in unspecified}
    without_definition = {
        key
        for key in campaigns
        if not insights["campaigns"][key]["explicit_definition_occurrences"]
        and not insights["campaigns"][key]["scope_versions_by_waiting_state"][
            "ambiguous"
        ]
    }
    print(
        f"  {len(campaigns)}/{distribution['campaign_records']} campaign records have at least one "
        f"such scope, across {len(unspecified)}/{distribution['scope_versions']} scope versions."
    )
    print(
        f"  {len(without_definition)}/{len(campaigns)} of those campaign records have "
        "no explicit or ambiguous definition in any selected scope."
    )
    for row in unspecified:
        print(f"  {_reference(row)} | {_citation(row['citation'], wording=True)}")

    _reactivation(timeline, insights, detailed=False)
    print("\n## Attested differences in offer conditions")
    print("  These are examples from retained terms of individual campaigns.")
    by_kind = Counter(row["kind"] for row in insights["condition_variants"])
    for row in insights["condition_variants"]:
        if by_kind[row["kind"]] < 2:
            continue
        print(
            f"\n  {_words(row['kind']).capitalize()} ({_words(row['subject'])}) | {_value(row['value'])}"
        )
        for example in row["examples"]:
            print(f"    {_reference(example)} | {_citation(example['citation'])}")


def history_report(path, filters, mode):
    timeline = eligibility_timeline(path, filters)
    if mode == "json":
        print(json.dumps(timeline, ensure_ascii=False, sort_keys=True, indent=2))
        return

    insights = historical_insights(timeline)
    headings = {
        "timeline": "Historical eligibility timeline",
        "insights": "Historical eligibility insights",
        "reactivation": "Property reactivation history",
    }
    print(f"# {headings[mode]}")
    print(
        f"Archive | {timeline['source_archive_id']} | eligibility extractor {timeline['extractor_version']}"
    )
    for field, value in timeline["filters"].items():
        if value:
            print(f"Filter | {_words(field)} = {value}")
    print(
        "Scope and conditions reflect retained wording. Its presence throughout a named period is unknown."
    )
    print(
        "Campaign counts use one document record per canonical URL. Separate offers and archived versions are shown within it."
    )
    print(
        "An unspecified wait means no interval was established by the extracted terms."
    )
    if mode == "timeline":
        print("\n## Offer scopes (campaign chronology)")
        for row in timeline["offer_scopes"]:
            _scope(row)
        print("\n## Document editions and related terms")
        for row in timeline["dated_terms"]:
            _scope(row, offer=False)
        _provenance(timeline)
    elif mode == "insights":
        _insights(timeline, insights)
    else:
        _reactivation(timeline, insights, detailed=True)
    _coverage(timeline)
