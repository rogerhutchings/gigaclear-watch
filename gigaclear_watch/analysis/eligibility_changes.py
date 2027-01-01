"""Read-only eligibility comparisons in original archive observation order."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from ..discovery import SITEMAP
from .eligibility_comparison import compare_interpretations, eligibility_profile_key
from .eligibility_report import eligibility_inventory
from .eligibility_scope_matching import ResponseScopes, relevant_issues
from .eligibility_timeline import TimelineFilters, project_observations
from .runner import _identity_key

CHANGE_CATEGORIES = (
    "baseline",
    "repeated_equivalent",
    "representative_response_changed",
    "semantic_change",
    "statement_change",
    "scope_change",
    "non_semantic_change",
    "uncertainty",
    "reversion",
    "gap",
    "not_applicable",
)
STATEMENT_CHANGES = {"state_change", "newly_stated", "no_longer_stated"}
REFERENCE_FIELDS = (
    "check_id",
    "observed_at",
    "check_status",
    "observation_status",
    "html_structure",
    "linked_snapshot_id",
    "structural_evidence_key",
    "structural_changed",
    "content_digest",
    "content_evidence_key",
    "content_verification_status",
    "response_id",
    "response_basis",
)


@dataclass(frozen=True)
class ChangeFilters:
    url: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    category: str | None = None
    review_status: str | None = None


def _timestamp(value):
    try:
        timestamp = datetime.fromisoformat(value)
        return timestamp.astimezone(UTC) if timestamp.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _reference(row):
    return {key: row.get(key) for key in REFERENCE_FIELDS} | {
        "source_check_exists": row.get("source_check_exists", True),
    }


def _window(before, after):
    lower = _timestamp(before["observed_at"]) if before else None
    upper = _timestamp(after["observed_at"])
    if before and lower and upper and lower < upper:
        return {
            "last_comparable_at": before["observed_at"],
            "observed_by": after["observed_at"],
        }
    if before is None and upper:
        return {"last_comparable_at": None, "observed_by": after["observed_at"]}
    return None


def _new_record(url, before, after):
    document = _identity_key("gigaclear-watch/document/v1", url)
    previous_id = before["check_id"] if before else None
    return {
        "change_id": _identity_key(
            "gigaclear-watch/eligibility-change/v1",
            document,
            previous_id,
            after["check_id"],
            before["response_id"] if before else None,
            after["response_id"],
        ),
        "url": url,
        "document_key": document,
        "categories": [],
        "before": before,
        "after": after,
        "comparison_window": None,
        "gap_reason": None,
        "gap_observations": [],
        "condition_changes": [],
        "scope_changes": [],
        "review_reasons": [],
        "representative_reverts_to": None,
        "interpretation_reverts_to": None,
    }


@dataclass
class _UrlHistory:
    previous: dict | None = None
    gaps: list = field(default_factory=list)
    representatives: dict = field(default_factory=dict)
    interpretations: dict = field(default_factory=dict)


def _observation_stream(inventory, evidence, by_issue):
    observations = list(project_observations(inventory, evidence))
    orphaned = [
        {
            "check_id": issues[0]["check_id"],
            "url": issues[0]["url"],
            "observation_status": "missing_check",
            "source_check_exists": False,
            "linked_snapshot_id": issues[0]["snapshot_id"],
        }
        for issues in by_issue.values()
        if any(
            issue["code"] == "structural_observation_missing_check" for issue in issues
        )
    ]
    return sorted((*observations, *orphaned), key=lambda row: row["check_id"])


def _compare(record, before_profile, after_profile):
    scopes, conditions = compare_interpretations(before_profile, after_profile)
    for change in (*scopes, *conditions):
        left = change.get("before_scopes", [change.get("before_scope")])
        right = change.get("after_scopes", [change.get("after_scope")])
        change["change_id"] = _identity_key(
            "gigaclear-watch/eligibility-delta/v1",
            record["change_id"],
            change["category"],
            *(row["scope_id"] for row in left),
            None,
            *(row["scope_id"] for row in right),
            change.get("kind"),
            change.get("subject"),
            change.get("restriction"),
        )
    record["scope_changes"] = scopes
    record["condition_changes"] = conditions
    categories = record["categories"]
    if any(change["category"] == "semantic_change" for change in conditions):
        categories.append("semantic_change")
    if any(change["category"] in STATEMENT_CHANGES for change in conditions):
        categories.append("statement_change")
    if any(change["category"] != "scope_correspondence_uncertain" for change in scopes):
        categories.append("scope_change")
    for change in scopes:
        if reason := change.get("review_reason"):
            record["review_reasons"].append(
                {
                    "code": change["category"],
                    "detail": reason,
                    "citations": [
                        row["anchor"]
                        for row in (*change["before_scopes"], *change["after_scopes"])
                    ],
                }
            )
    for change in conditions:
        record["review_reasons"].extend(change["review_reasons"])
    seen = {
        (issue.get("side"), issue.get("issue_id")) for issue in record["review_reasons"]
    }
    for side, profile in (("before", before_profile), ("after", after_profile)):
        for row in profile.rows.values():
            record["review_reasons"].extend(
                {"side": side, **issue}
                for issue in relevant_issues(row)
                if (side, issue["issue_id"]) not in seen
            )
    if (
        categories == ["representative_response_changed"]
        and not record["review_reasons"]
    ):
        categories.append("non_semantic_change")


def _records(inventory):
    evidence = {
        item["evidence_key"]: item
        for result in inventory["results"]
        for item in result["evidence"]
    }
    interpreted = {
        result["response_id"]: result
        for result in inventory["results"]
        if result["scopes"] and result["outcome"] in {"completed", "not_substantive"}
    }
    profiles = {}
    interpretations = {}

    def profile(response_id):
        if response_id not in profiles:
            profiles[response_id] = ResponseScopes.from_result(interpreted[response_id])
            interpretations[response_id] = eligibility_profile_key(
                profiles[response_id]
            )
        return profiles[response_id]

    issues = defaultdict(list)
    for issue in inventory["observation_issues"]:
        issues[issue["check_id"], issue["url"]].append(issue)

    histories = defaultdict(_UrlHistory)
    for observation in _observation_stream(inventory, evidence, issues):
        url = observation["url"]
        current = _reference(observation)
        history = histories[url]
        previous = history.previous
        record = _new_record(url, previous, current)
        record["review_reasons"].extend(issues[current["check_id"], url])
        response_id = current["response_id"]
        if url == SITEMAP:
            record["categories"].append("not_applicable")
        elif (
            current["observation_status"] != "verified_structure"
            or response_id not in interpreted
        ):
            record["categories"].extend(("gap", "uncertainty"))
            record["gap_reason"] = (
                "uninterpreted_response"
                if current["observation_status"] == "verified_structure"
                else current["observation_status"]
            )
            if (
                record["gap_reason"] not in {"digest_only", "failed_check"}
                and not record["review_reasons"]
            ):
                record["review_reasons"].append(
                    {
                        "code": record["gap_reason"],
                        "detail": "No verified and interpreted structural response is available for comparison.",
                    }
                )
            history.gaps.append(current)
        else:
            after_profile = profile(response_id)
            record["gap_observations"] = history.gaps
            history.gaps = []
            record["comparison_window"] = _window(previous, current)
            categories = record["categories"]
            change_reasons = []
            if previous is None:
                categories.append("baseline")
                change_reasons = [
                    issue
                    for row in after_profile.rows.values()
                    for issue in relevant_issues(row)
                ]
            elif previous["response_id"] == response_id:
                categories.append("repeated_equivalent")
            else:
                categories.append("representative_response_changed")
                before_id = previous["response_id"]
                _compare(record, profile(before_id), after_profile)
                record["representative_reverts_to"] = history.representatives.get(
                    response_id
                )
                interpreted_key = interpretations[response_id]
                if (
                    interpreted_key is not None
                    and interpretations[before_id] not in (None, interpreted_key)
                    and not record["review_reasons"]
                ):
                    record["interpretation_reverts_to"] = history.interpretations.get(
                        interpreted_key
                    )
                if (
                    record["representative_reverts_to"]
                    or record["interpretation_reverts_to"]
                ):
                    categories.append("reversion")
            if record["comparison_window"] is None:
                record["review_reasons"].append(
                    {
                        "code": "uncertain_observation_timestamps",
                        "detail": "Check IDs preserve observation order. The recorded timestamps do not establish a chronological interval.",
                    }
                )
            record["review_reasons"].extend(change_reasons)
            if record["gap_observations"] or record["review_reasons"]:
                categories.append("uncertainty")
            history.previous = current
            history.representatives[response_id] = current
            if (key := interpretations[response_id]) is not None:
                history.interpretations[key] = current
        record["review_required"] = bool(record["review_reasons"])
        yield record


def change_summary(records):
    categories = Counter(category for row in records for category in row["categories"])
    gaps = {row["after"]["check_id"] for row in records if "gap" in row["categories"]}
    bridged = {item["check_id"] for row in records for item in row["gap_observations"]}
    return {
        "source_checks": sum(row["after"]["source_check_exists"] for row in records),
        "records": len(records),
        "observed_urls": len({row["url"] for row in records}),
        "verified_structural_checks": sum(
            row["after"]["observation_status"] == "verified_structure"
            for row in records
        ),
        "interpreted_structural_checks": sum(
            categories[item]
            for item in (
                "baseline",
                "repeated_equivalent",
                "representative_response_changed",
            )
        ),
        "interpreted_urls": len(
            {
                row["url"]
                for row in records
                if any(
                    category in row["categories"]
                    for category in (
                        "baseline",
                        "repeated_equivalent",
                        "representative_response_changed",
                    )
                )
            }
        ),
        "comparable_pairs": categories["repeated_equivalent"]
        + categories["representative_response_changed"],
        "substantive_transitions": sum(
            bool(
                {"semantic_change", "statement_change", "scope_change"}
                & set(row["categories"])
            )
            for row in records
        ),
        "comparisons_spanning_gaps": sum(
            bool(row["before"] and row["gap_observations"]) for row in records
        ),
        "baselines_preceded_by_gaps": sum(
            bool(not row["before"] and row["gap_observations"]) for row in records
        ),
        "gap_records_without_later_endpoint_in_selection": len(gaps - bridged),
        "review_records": sum(row["review_required"] for row in records),
        "gap_reasons": dict(
            sorted(
                Counter(
                    row["gap_reason"] for row in records if row["gap_reason"]
                ).items()
            )
        ),
        "categories": {key: categories[key] for key in CHANGE_CATEGORIES},
    }


def changes_from_inventory(inventory, filters=ChangeFilters()):
    """Compare full histories before applying report filters."""
    bounds = TimelineFilters(filters.date_from, filters.date_to).date_bounds()
    records = list(_records(inventory))

    def matches(row):
        if filters.url and row["url"] != filters.url:
            return False
        if filters.category and filters.category not in row["categories"]:
            return False
        if filters.review_status and row["review_required"] != (
            filters.review_status == "required"
        ):
            return False
        if filters.date_from or filters.date_to:
            observed = _timestamp(row["after"]["observed_at"])
            return observed is not None and bounds[0] <= observed.date() <= bounds[1]
        return True

    selected = [row for row in records if matches(row)]
    return {
        "source_archive_id": inventory["source_archive_id"],
        "extractor_version": inventory["extractor_version"],
        "filters": asdict(filters),
        "source_coverage": change_summary(records),
        "selection_summary": change_summary(selected),
        "observation_issues": inventory["observation_issues"],
        "records": selected,
    }


def eligibility_changes(path, filters=ChangeFilters()):
    return changes_from_inventory(eligibility_inventory(path), filters)
