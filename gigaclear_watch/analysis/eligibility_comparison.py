"""Evidence-backed differences between two interpreted responses to one URL."""

import json
from collections import Counter, defaultdict

from .eligibility_scope_matching import match_scopes, relevant_issues, scope_reference
from .eligibility_timeline import DEFINITION

DETERMINATE = {"explicit", "inherited"}
ISSUE_KINDS = {
    "conflicting_allocation_wording": "allocation_limit",
    "conflicting_switching_threshold": "switching_contract_remaining",
    "conflicting_disconnection_waits": DEFINITION,
    "possible_inheritance": DEFINITION,
    "unparsed_customer_definition": DEFINITION,
    "unresolved_shared_wait": DEFINITION,
}


def _condition_key(condition):
    kind = condition["kind"]
    # Exclusions in one scope can be independent requirements.
    restriction = (condition["value"] or {}).get("restriction", "")
    return (
        kind,
        condition["subject"],
        restriction if kind == "offer_restriction" else "",
    )


def _facts(conditions):
    return {(item["state"], item["semantic_key"]) for item in conditions}


def _wording(conditions):
    return Counter(
        tuple(cite["excerpt"] for cite in item["citations"]) for item in conditions
    )


def _values(conditions):
    return {item["semantic_key"] for item in conditions if item["state"] in DETERMINATE}


def _field_values(conditions, source_scopes):
    values = defaultdict(dict)

    def add(key, value):
        values[key][json.dumps(value, ensure_ascii=False, sort_keys=True)] = value

    for condition in conditions:
        add("state", condition["state"])
        for key, value in (condition["value"] or {}).items():
            add(key, value)
        if condition["state"] == "inherited":
            sid = condition["source_condition_id"]
            add("inheritance_source_scope", source_scopes.get(sid))
    return {
        key: [items[value] for value in sorted(items)] for key, items in values.items()
    }


def _condition_reasons(kind, subject, sc_old, sc_new, old, new):
    reasons = []
    for side, scope in (("before", sc_old), ("after", sc_new)):
        for issue in relevant_issues(scope):
            code = issue["code"]
            if (
                code == "unclear_section_boundary"
                or ISSUE_KINDS.get(code) == kind
                or (
                    code == "unparsed_customer_definition"
                    and kind == "customer_status"
                    and subject in {"applicant", "referred_applicant"}
                )
            ):
                reasons.append({"side": side, **issue})
    if not reasons and (
        any(item["state"] == "ambiguous" for item in (*old, *new))
        or (kind == DEFINITION and max(len(_values(old)), len(_values(new))) > 1)
    ):
        reasons.append(
            {
                "code": "indeterminate_condition",
                "detail": "At least one response leaves the operative condition unclear.",
                "citations": [item["citations"][0] for item in (*old, *new)],
            }
        )
    return reasons


def _condition_changes(old, new, skipped, old_sources, new_sources):
    grouped = defaultdict(lambda: ([], []))
    for side, row in enumerate((old, new)):
        for condition in row["conditions"]:
            if condition["occurrence_id"] not in skipped:
                grouped[_condition_key(condition)][side].append(condition)

    for (kind, subject, restriction), (before, after) in sorted(grouped.items()):
        left = _field_values(before, old_sources)
        right = _field_values(after, new_sources)
        changes = {
            key: {"before": left.get(key, []), "after": right.get(key, [])}
            for key in sorted(left.keys() | right.keys())
            if left.get(key) != right.get(key)
        }
        wording_changed = _wording(before) != _wording(after)
        if not changes and _facts(before) != _facts(after):
            changes["condition_combinations"] = {
                "before": list(dict.fromkeys(item["semantic_key"] for item in before)),
                "after": list(dict.fromkeys(item["semantic_key"] for item in after)),
            }
        if not changes and not wording_changed:
            continue
        reasons = _condition_reasons(kind, subject, old, new, before, after)
        old_values, new_values = _values(before), _values(after)
        if reasons:
            category = "interpretation_uncertain"
        elif not changes:
            category = "equivalent_clause_edit"
        elif old_values and not new_values:
            category = "no_longer_stated"
            if kind == DEFINITION:
                reasons.append(
                    {
                        "code": "waiting_definition_no_longer_supported",
                        "detail": "The later response supplies no supported definition for this scope. Its wording may be outside the extractor's coverage.",
                        "citations": [item["citations"][0] for item in after]
                        or [new["anchor"]],
                    }
                )
        elif new_values and not old_values:
            category = "newly_stated"
        elif old_values != new_values:
            category = "semantic_change"
        else:
            category = "state_change"
        yield {
            "category": category,
            "kind": kind,
            "subject": subject,
            "restriction": restriction or None,
            "before_scope": scope_reference(old),
            "after_scope": scope_reference(new),
            "before_conditions": before,
            "after_conditions": after,
            "changed_fields": changes,
            "occurrence_count_changed": len(before) != len(after),
            "review_reasons": reasons,
        }


def _scope_change(category, before, after, **details):
    return {
        "category": category,
        "before_scopes": [scope_reference(row) for row in before],
        "after_scopes": [scope_reference(row) for row in after],
        "before_conditions": [item for row in before for item in row["conditions"]],
        "after_conditions": [item for row in after for item in row["conditions"]],
        **details,
    }


def _condition_placements(profile):
    facts = defaultdict(dict)
    for sid, row in profile.rows.items():
        for item in row["conditions"]:
            if item["state"] == "explicit":
                key = (
                    *_condition_key(item),
                    item["semantic_key"],
                    item["citations"][0]["excerpt"],
                )
                facts[key].setdefault(sid, []).append(item)
    return facts


def _relocations(before, after, matches, ambiguous_old, ambiguous_new):
    left, right = _condition_placements(before), _condition_placements(after)
    moved = defaultdict(lambda: ([], []))
    targets = {new for new, _, _ in matches.values()}
    for key, old_scopes in left.items():
        new_scopes = right.get(key, {})
        if len(old_scopes) != 1 or len(new_scopes) != 1:
            continue
        ((old, old_items),) = old_scopes.items()
        ((new, new_items),) = new_scopes.items()
        if (
            old in ambiguous_old
            or new in ambiguous_new
            or (old not in matches and new not in targets)
            or (old in matches and matches[old][0] == new)
        ):
            continue
        moved[old, new][0].extend(old_items)
        moved[old, new][1].extend(new_items)

    for (old, new), (old_items, new_items) in moved.items():
        yield {
            "category": "clause_scope_reassigned",
            "before_scopes": [scope_reference(before.rows[old])],
            "after_scopes": [scope_reference(after.rows[new])],
            "before_conditions": old_items,
            "after_conditions": new_items,
            "review_reason": "The same wording appears under another scope. The effect on applicability requires review.",
        }


def _source_keys(profile, scope_keys=None):
    return {
        item["occurrence_id"]: scope_keys.get(sid, sid)
        if scope_keys is not None
        else row["offer_key"]
        for sid, row in profile.rows.items()
        for item in row["conditions"]
    }


def eligibility_profile_key(profile):
    """Comparable interpretation for recurrence, excluding clause count and wording."""
    if any(
        profile.repeated(sid)
        or relevant_issues(row)
        or any(item["state"] == "ambiguous" for item in row["conditions"])
        for sid, row in profile.rows.items()
        if sid in profile.relevant
    ):
        return None
    sources = _source_keys(profile)
    return tuple(
        sorted(
            (
                row["offer_key"],
                row["label"].casefold(),
                tuple(
                    sorted(
                        {
                            (
                                item["state"],
                                item["semantic_key"] or "",
                                (sources.get(item["source_condition_id"]) or "")
                                if item["state"] == "inherited"
                                else "",
                            )
                            for item in row["conditions"]
                        }
                    )
                ),
            )
            for sid, row in profile.rows.items()
            if sid in profile.relevant
        )
    )


def compare_interpretations(before, after):
    matches, removed, added, ambiguous_old, ambiguous_new = match_scopes(before, after)
    scope_changes = list(
        _relocations(before, after, matches, ambiguous_old, ambiguous_new)
    )
    moved_occurrences = {
        condition["occurrence_id"]
        for change in scope_changes
        for side in ("before_conditions", "after_conditions")
        for condition in change[side]
    }
    if ambiguous_old or ambiguous_new:
        scope_changes.append(
            _scope_change(
                "scope_correspondence_uncertain",
                [before.rows[sid] for sid in removed if sid in ambiguous_old],
                [after.rows[sid] for sid in added if sid in ambiguous_new],
                review_reason="The retained headings and clauses do not establish a unique correspondence.",
            )
        )
    for sid in removed:
        if sid not in ambiguous_old:
            scope_changes.append(
                _scope_change("scope_no_longer_stated", [before.rows[sid]], [])
            )
    for sid in added:
        if sid not in ambiguous_new:
            scope_changes.append(
                _scope_change("scope_newly_stated", [], [after.rows[sid]])
            )

    conditions = []
    old_keys = {sid: row["offer_key"] for sid, row in before.rows.items()}
    old_sources = _source_keys(before, old_keys)
    new_sources = _source_keys(
        after, {new: old_keys[old] for old, (new, _, _) in matches.items()}
    )
    for old, (new, basis, citations) in matches.items():
        if old not in before.relevant and new not in after.relevant:
            continue
        left, right = before.rows[old], after.rows[new]
        changes = []
        # Campaign extraction also has a document wrapper with the same heading.
        if left["label"].casefold() != right["label"].casefold() and (
            left["kind"] != "document" or left["conditions"] or right["conditions"]
        ):
            changes.append("scope_renamed")
        parent = left["parent_scope_id"]
        if parent and (
            parent not in matches or matches[parent][0] != right["parent_scope_id"]
        ):
            changes.append("scope_moved")
        if changes:
            scope_changes.append(
                _scope_change(
                    "scope_matched_with_changes",
                    [left],
                    [right],
                    changes=changes,
                    match_basis=basis,
                    matching_citations=citations,
                )
            )
        conditions.extend(
            {**change, "match_basis": basis}
            for change in _condition_changes(
                left, right, moved_occurrences, old_sources, new_sources
            )
        )
    return scope_changes, conditions
