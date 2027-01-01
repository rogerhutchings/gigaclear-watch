"""Counting and comparison of archived eligibility evidence."""

from collections import defaultdict

from .eligibility_timeline import (
    DEFINITION,
    WAIT_STATES,
    _date_interval,
    calendar_bounds,
    offer_dates,
)

COMPARISON_KINDS = {
    "property_connection",
    "property_serviceability",
    "reactivation_status",
    "sales_channel",
}


def _reference(row):
    fields = (
        "campaign_key",
        "campaign_name",
        "title",
        "kind",
        "label",
        "url",
        "scope_id",
        "offer_key",
        "response_id",
        "waiting_state",
        "offer_types",
        "reactivation_placement",
        "anchor",
    )
    return {key: row[key] for key in fields if key in row}


def _occurrence(row, condition, captures):
    return {
        **_reference(row),
        "occurrence_id": condition["occurrence_id"],
        "citation": condition["citations"][0],
        "content_version_keys": captures[row["response_id"]],
    }


def _earliest(candidates):
    """Distinguish exact local starts from possible earlier dating evidence."""
    exact, uncertain, excluded, undated = [], [], [], []
    for row in candidates:
        reference = _reference(row)
        definitions = [
            condition["citations"][0]
            for condition in row["conditions"]
            if condition["kind"] == DEFINITION and condition["state"] == "explicit"
        ]
        contradictory = [
            item
            for item in (*row["dates"], *(row["period"] or {}).get("dates", ()))
            if item["start"] and item["end"] and _date_interval(item) is None
        ]
        for item in row["dates"]:
            if item in contradictory:
                excluded.append({**reference, "date": item})
        dated = False
        for item in offer_dates(row):
            if not item["start"] or _date_interval(item) is None:
                continue
            if contradictory and (
                item["kind"] == "heading_period" or item not in row["dates"]
            ):
                continue
            dated = True
            lower, upper = calendar_bounds(item["start"])
            if item not in row["dates"]:
                dating = "parent_or_campaign_context"
            elif item["kind"] == "event":
                dating = "related_event"
            elif item["precision"] == "month":
                dating = "month_level"
            elif item["basis"] == "explicit" or (
                (start := item.get("components", {}).get("start"))
                and not start["inferred"]
            ):
                dating = "exact_stated"
            else:
                dating = "inferred_or_partial"
            entry = {
                **reference,
                "date": item,
                "dating": dating,
                "definitions": definitions,
            }
            (exact if dating == "exact_stated" else uncertain).append(
                (lower, upper, entry)
            )
        if not dated:
            undated.append(reference)
    exact_cutoff = min((lower for lower, _, _ in exact), default=None)
    uncertain_cutoff = exact_cutoff or min(
        (upper for _, upper, _ in uncertain), default=None
    )
    return {
        "earliest_clearly_dated": [
            entry for lower, _, entry in exact if lower == exact_cutoff
        ],
        "possible_earlier_or_tied_candidates": [
            entry for lower, _, entry in uncertain if lower <= uncertain_cutoff
        ],
        "excluded_contradictory_ranges": excluded,
        "supported_definition_scopes_without_dated_start": undated,
    }


def _distribution(offers, offer_type=None):
    rows = [
        row for row in offers if offer_type is None or offer_type in row["offer_types"]
    ]
    campaigns = {row["campaign_key"] for row in rows}
    scopes = {row["offer_key"] for row in rows}
    explicit = [
        row
        for row in rows
        if any(
            condition["kind"] == DEFINITION and condition["state"] == "explicit"
            for condition in row["conditions"]
        )
    ]
    return {
        "campaign_records": len(campaigns),
        "campaign_records_with_explicit_definition": len(
            {row["campaign_key"] for row in explicit}
        ),
        "offer_scopes": len(scopes),
        "offer_scopes_with_explicit_definition": len(
            {row["offer_key"] for row in explicit}
        ),
        "scope_versions": len(rows),
        "scope_versions_by_waiting_state": {
            state: sum(row["waiting_state"] == state for row in rows)
            for state in WAIT_STATES
        },
        "explicit_definition_occurrences": sum(
            condition["kind"] == DEFINITION and condition["state"] == "explicit"
            for row in rows
            for condition in row["conditions"]
        ),
    }


def historical_insights(timeline):
    """Summarise a timeline selection, with source coverage available separately."""
    offers = timeline["offer_scopes"]
    terms = [row for row in timeline["dated_terms"] if "campaign_key" not in row]
    captures = defaultdict(list)
    for evidence in timeline["captures"]:
        if (
            evidence["kind"] == "content_version"
            and evidence["verification_status"] == "verified"
        ):
            captures[evidence["response_id"]].append(evidence["evidence_key"])

    definitions = {}
    variants = {}
    eligible = []
    unspecified = []
    campaign_labels = defaultdict(list)
    for row in (*offers, *terms):
        campaign = row.get("campaign_key")
        if campaign and row["campaign_name"] not in campaign_labels[campaign]:
            campaign_labels[campaign].append(row["campaign_name"])
        for condition in row["conditions"]:
            if condition["state"] != "explicit":
                continue
            if condition["kind"] == DEFINITION:
                group = definitions.setdefault(
                    condition["semantic_key"],
                    {"value": condition["value"], "occurrences": []},
                )
                group["occurrences"].append(_occurrence(row, condition, captures))
            if campaign and condition["kind"] in COMPARISON_KINDS:
                variant = variants.setdefault(
                    condition["semantic_key"],
                    {
                        "kind": condition["kind"],
                        "subject": condition["subject"],
                        "value": condition["value"],
                        "examples": {},
                    },
                )
                variant["examples"].setdefault(
                    campaign, {**_reference(row), "citation": condition["citations"][0]}
                )
        if campaign and row["waiting_state"] == "explicit":
            eligible.append(row)
        if (
            campaign
            and row["waiting_state"] == "unspecified"
            and (
                audience := [
                    item
                    for item in row["conditions"]
                    if item["kind"] == "customer_status"
                    and item["subject"] in {"applicant", "referred_applicant"}
                    and item["value"]["status"] == "new"
                ]
            )
        ):
            unspecified.append(
                {**_reference(row), "citation": audience[0]["citations"][0]}
            )

    for group in definitions.values():
        occurrences = group["occurrences"]
        group["campaign_records"] = len(
            {row["campaign_key"] for row in occurrences if "campaign_key" in row}
        )
        group["content_versions"] = len(
            {key for row in occurrences for key in row["content_version_keys"]}
        )
        wording = defaultdict(list)
        for occurrence in occurrences:
            wording[occurrence["citation"]["excerpt"]].append(
                occurrence["occurrence_id"]
            )
        group["wording"] = dict(sorted(wording.items()))

    reactivation = [row for row in offers if row["reactivation_placement"]]
    return {
        **_earliest(eligible),
        "definitions": dict(sorted(definitions.items())),
        "content_versions_with_explicit_definitions": len(
            {
                key
                for group in definitions.values()
                for occurrence in group["occurrences"]
                for key in occurrence["content_version_keys"]
            }
        ),
        "scope_distribution": _distribution(offers),
        "offer_types": {
            offer_type: _distribution(offers, offer_type)
            for offer_type in sorted(
                {item for row in offers for item in row["offer_types"]}
            )
        },
        "campaigns": {
            key: {
                "names": names,
                **_distribution([row for row in offers if row["campaign_key"] == key]),
            }
            for key, names in campaign_labels.items()
        },
        "new_customer_scopes_without_stated_wait": unspecified,
        "reactivation": {
            "distribution": _distribution(reactivation),
            "by_placement": {
                placement: _distribution(
                    [
                        row
                        for row in reactivation
                        if row["reactivation_placement"] == placement
                    ]
                )
                for placement in ("dedicated", "embedded")
            },
            "scopes": [_reference(row) for row in reactivation],
        },
        "condition_variants": [
            {**variant, "examples": list(variant["examples"].values())}
            for variant in sorted(
                variants.values(), key=lambda item: (item["kind"], str(item["value"]))
            )
        ],
    }
