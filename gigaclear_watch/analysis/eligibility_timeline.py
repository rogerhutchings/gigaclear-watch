"""Historical views of the GC-05b evidence inventory."""

import re
from calendar import monthrange
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime

from ..discovery import SITEMAP
from .classification import CATEGORIES
from .eligibility import VOUCHER_HEADING
from .eligibility_report import eligibility_inventory
from .observations import SUCCESSFUL_CHECKS
from .runner import _identity_key

WAIT_STATES = ("explicit", "inherited", "unspecified", "ambiguous", "not_assessed")
OFFER_TYPES = {
    *CATEGORIES,
    "bill_credit",
    "installation",
} - {"discovery", "navigation"}
PERIOD_KINDS = {"campaign_window", "campaign_start", "heading_period"}
DEFINITION = "disconnection_wait"


def calendar_bounds(value):
    """Inclusive bounds for sorting/filtering at the precision of a calendar label."""
    if not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
        raise ValueError(f"Expected YYYY, YYYY-MM or YYYY-MM-DD, got {value!r}")
    parts = [int(part) for part in value.split("-")]
    if len(parts) == 1:
        return date(parts[0], 1, 1), date(parts[0], 12, 31)
    if len(parts) == 2:
        year, month = parts
        return date(year, month, 1), date(year, month, monthrange(year, month)[1])
    day = date(*parts)
    return day, day


@dataclass(frozen=True)
class TimelineFilters:
    date_from: str | None = None
    date_to: str | None = None
    condition_state: str | None = None
    offer_type: str | None = None

    def date_bounds(self):
        lower = calendar_bounds(self.date_from)[0] if self.date_from else date.min
        upper = calendar_bounds(self.date_to)[1] if self.date_to else date.max
        if lower > upper:
            raise ValueError("--from must be on or before --to")
        return lower, upper


def _date_interval(item):
    first = item["start"] or item["end"]
    last = item["end"] or item["start"]
    if not first:
        return None
    lower, upper = calendar_bounds(first)[0], calendar_bounds(last)[1]
    # Preserve contradictory source intervals without treating them as a window.
    return (lower, upper) if lower <= upper else None


def _date_sort(items):
    intervals = [bounds for item in items if (bounds := _date_interval(item))]
    return min(intervals, default=(date.max, date.max))


def _matches_dates(items, bounds):
    lower, upper = bounds
    return any(
        interval[0] <= upper and interval[1] >= lower
        for item in items
        if (interval := _date_interval(item))
    )


def _timestamp_key(value):
    try:
        parsed = datetime.fromisoformat(value)
        return (False, parsed.astimezone(UTC)) if parsed.tzinfo else (True, str(value))
    except (TypeError, ValueError, OverflowError):
        return True, str(value)


def _periods(dates):
    periods = [item for item in dates if item["kind"] in PERIOD_KINDS]
    # Use stated calendar bounds when present, without discarding title evidence.
    stated = [
        item for item in periods if item["kind"] != "heading_period" and item["start"]
    ]
    return stated or periods


def _wait_state(conditions, reactivation):
    waits = [condition for condition in conditions if condition["kind"] == DEFINITION]
    states = {condition["state"] for condition in waits}
    if not states:
        return "unspecified" if reactivation else "not_assessed"
    if len(states) > 1 or len({condition["semantic_key"] for condition in waits}) > 1:
        return "ambiguous"
    return waits[0]["state"]


def _offer_types(category, scope, parent_types, conditions):
    if scope["kind"] == "campaign" or not parent_types:
        types = [category]
    else:
        types = list(parent_types)
    if VOUCHER_HEADING.search(scope["label"]):
        types = ["voucher"]
    elif scope["label"] == "Bill credit":
        types = ["bill_credit"]
    elif scope["label"] == "Free expert installation":
        types = ["installation"]
    reactivation = {
        condition["value"]["reactivation"]
        for condition in conditions
        if condition["kind"] == "reactivation_status"
    }
    if False in reactivation and True not in reactivation and "reactivation" in types:
        types.remove("reactivation")
    if (
        True in reactivation
        or re.fullmatch(r"reactivation(?: offer)?[:.]?", scope["label"], re.IGNORECASE)
    ) and "reactivation" not in types:
        types.append("reactivation")
    return types


def response_scopes(result):
    """Attach stable historical scope keys and context to one interpreted response."""
    campaign = next(
        (scope for scope in result["scopes"] if scope["kind"] == "campaign"), None
    )
    by_scope = defaultdict(list)
    for field in ("conditions", "timings", "issues"):
        for item in result[field]:
            by_scope[item["scope_id"], field].append(item)

    context = {
        key: result[key]
        for key in ("url", "document_key", "response_id", "title", "primary_category")
    }
    if campaign:
        context.update(
            campaign_key=result["document_key"],
            campaign_name=(
                result["title"].partition("|")[0].strip()
                if campaign["label"].casefold() == "voucher promotion terms"
                else campaign["label"]
            ),
        )

    scopes = {}
    counts = Counter()
    for scope in result["scopes"]:
        scope_id = scope["scope_id"]
        conditions = by_scope[scope_id, "conditions"]
        timings = by_scope[scope_id, "timings"]
        issues = by_scope[scope_id, "issues"]
        parent = scopes.get(scope["parent_scope_id"])
        kind = scope["kind"]
        label = scope["label"]
        identity_label = "" if kind in {"campaign", "document"} else label.casefold()
        parent_key = parent["offer_key"] if parent else None
        identity = (parent_key, kind, identity_label)
        counts[identity] += 1
        offer_key = _identity_key(
            "gigaclear-watch/historical-scope/v1",
            result["document_key"],
            *identity,
            counts[identity],
        )
        types = _offer_types(
            result["primary_category"],
            scope,
            parent["offer_types"] if parent else [],
            conditions,
        )
        placement = None
        if kind != "document" and "reactivation" in types:
            placement = (
                "dedicated"
                if result["primary_category"] == "reactivation"
                else "embedded"
            )

        local_periods = _periods(scope["dates"])
        ancestor = parent and parent["period"]
        if ancestor is None and campaign and campaign["scope_id"] in scopes:
            ancestor = scopes[campaign["scope_id"]]["period"]
        period = (
            {"scope_id": scope_id, "dates": local_periods}
            if local_periods
            else ancestor
        )
        row = {
            **context,
            **scope,
            "offer_key": offer_key,
            "offer_types": types,
            "reactivation_placement": placement,
            "waiting_state": _wait_state(conditions, placement),
            "period": period,
            "campaign_dates": campaign["dates"] if campaign else [],
            "conditions": conditions,
            "timings": timings,
            "issues": issues,
        }
        scopes[scope_id] = row
        yield row


def _response_rows(result):
    offers = []
    dated_terms = []
    for row in response_scopes(result):
        campaign = "campaign_key" in row
        if (
            campaign
            and row["kind"] != "document"
            and (
                row["kind"] == "campaign"
                or row["conditions"]
                or row["timings"]
                or row["dates"]
                or row["issues"]
            )
        ):
            offers.append(row)

        term_dates = [
            item
            for item in row["dates"]
            if not campaign or item["kind"] not in PERIOD_KINDS
        ]
        if term_dates or (
            not campaign and (row["conditions"] or row["timings"] or row["issues"])
        ):
            dated_terms.append({**row, "dates": term_dates})
    return offers, dated_terms


def offer_dates(row):
    """Filter and order by a local period, or by clearly labelled campaign context."""
    local_dates = [item for item in row["dates"] if _date_interval(item)]
    period = row["period"]
    events = [item for item in local_dates if item["kind"] == "event"]
    if events and not any(
        item["kind"] != "heading_period" for item in (period or {}).get("dates", ())
    ):
        return events
    if period and (
        period["scope_id"] == row["scope_id"]
        and any(_date_interval(item) for item in period["dates"])
    ):
        return period["dates"]
    if local_dates:
        return local_dates
    return period["dates"] if period else []


def project_observations(inventory, evidence_by_key):
    """Add coverage labels without changing GC-05b response attribution."""
    for observation in inventory["observations"]:
        key = observation["content_evidence_key"]
        evidence = evidence_by_key.get(key)
        content_status = evidence["verification_status"] if evidence else None
        success = observation["check_status"] in SUCCESSFUL_CHECKS
        structure = observation["structure_status"]
        if structure == "invalid_link":
            status = "invalid_link"
        elif not success:
            status = "failed_check"
        elif structure == "observed":
            status = "verified_structure"
        elif structure in {"unverified_snapshot", "unsupported_fingerprint"}:
            status = structure
        elif content_status != "verified":
            status = "missing_or_unverified_evidence"
        else:
            status = "digest_only"
        xml = observation["url"] == SITEMAP
        yield {
            **observation,
            "observation_status": status,
            "content_verification_status": content_status,
            "html_structure": "not_applicable_xml" if xml else structure,
        }


def history_from_inventory(inventory, filters=TimelineFilters()):
    """Project evidence onto independent campaign, term and archive chronologies."""
    bounds = filters.date_bounds()
    date_filter = bool(filters.date_from or filters.date_to)
    offers, terms, captures = [], [], []
    for result in inventory["results"]:
        if result["outcome"] == "completed":
            rows, dated = _response_rows(result)
            offers.extend(rows)
            terms.extend(dated)
        captures.extend(
            {
                **evidence,
                "url": result["url"],
                "title": result["title"],
                "document_key": result["document_key"],
                "response_id": result["response_id"],
                "response_outcome": result["outcome"],
            }
            for evidence in result["evidence"]
        )

    def matches_conditions(row):
        return (
            not filters.condition_state
            or row["waiting_state"] == filters.condition_state
        ) and (not filters.offer_type or filters.offer_type in row["offer_types"])

    offers = [
        row
        for row in offers
        if (not date_filter or _matches_dates(offer_dates(row), bounds))
        and matches_conditions(row)
    ]
    terms = [
        row
        for row in terms
        if (not date_filter or _matches_dates(row["dates"], bounds))
        and matches_conditions(row)
    ]
    evidence = {item["evidence_key"]: item for item in captures}
    observations = list(project_observations(inventory, evidence))
    observation_counts = Counter(
        (row["observation_status"], row["html_structure"]) for row in observations
    )
    return {
        "source_archive_id": inventory["source_archive_id"],
        "extractor_version": inventory["extractor_version"],
        "filters": asdict(filters),
        "source_coverage": inventory["coverage"],
        "offer_scopes": sorted(
            offers, key=lambda row: (_date_sort(offer_dates(row)), row["url"])
        ),
        "dated_terms": sorted(
            terms, key=lambda row: (_date_sort(row["dates"]), row["url"])
        ),
        "captures": sorted(
            captures,
            key=lambda row: (_timestamp_key(row["captured_at"]), row["evidence_key"]),
        ),
        "observations": observations,
        "observation_coverage": {
            "source_checks": len(observations),
            "by_status": [
                {"status": status, "html_structure": structure, "checks": count}
                for (status, structure), count in sorted(observation_counts.items())
            ],
        },
        "observation_issues": inventory["observation_issues"],
        "unavailable_responses": [
            {"url": row["url"], "outcome": row["outcome"], "detail": row["detail"]}
            for row in inventory["results"]
            if row["outcome"] in {"unavailable", "unsupported"}
        ],
    }


def eligibility_timeline(path, filters=TimelineFilters()):
    """Read and project one consistent archive snapshot."""
    return history_from_inventory(eligibility_inventory(path), filters)
