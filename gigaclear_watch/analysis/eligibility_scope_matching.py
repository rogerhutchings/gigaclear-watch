"""Conservative correspondence between scopes of two responses to one URL."""

from collections import Counter, defaultdict
from dataclasses import dataclass

from .eligibility_timeline import DEFINITION, response_scopes

CONDITION_REVIEW_CODES = {
    "conflicting_allocation_wording",
    "conflicting_disconnection_waits",
    "conflicting_switching_threshold",
    "possible_inheritance",
    "unclear_section_boundary",
    "unparsed_customer_definition",
    "unresolved_shared_wait",
}


def scope_reference(row):
    return {
        key: row[key]
        for key in (
            "scope_id",
            "offer_key",
            "parent_scope_id",
            "kind",
            "label",
            "anchor",
        )
    }


def _label(row):
    return row["label"].casefold()


def _local_support(row):
    """Use exact explicit excerpts. An audience derived from a wait is the same evidence."""
    waits = {
        citation["location"]
        for condition in row["conditions"]
        if condition["kind"] == DEFINITION
        for citation in condition["citations"]
    }
    support = {}
    for condition in row["conditions"]:
        if condition["state"] != "explicit":
            continue
        citation = condition["citations"][0]
        contextual = citation["location"] not in waits and condition["kind"] not in {
            "customer_status",
            "minimum_contract_term",
        }
        support[citation["excerpt"]] = (citation, contextual)
    return support


@dataclass
class ResponseScopes:
    rows: dict
    relevant: set
    siblings: dict
    support: dict
    support_counts: Counter

    @classmethod
    def from_result(cls, result):
        rows = {row["scope_id"]: row for row in response_scopes(result)}
        relevant = set()
        siblings = defaultdict(list)
        support = {}
        for sid, row in rows.items():
            siblings[row["parent_scope_id"], row["kind"], _label(row)].append(sid)
            support[sid] = _local_support(row)
        # Include ancestor headings when they delimit another eligibility scope.
        for sid, row in reversed(rows.items()):
            if sid in relevant or row["conditions"] or relevant_issues(row):
                relevant.add(sid)
                if parent := row["parent_scope_id"]:
                    relevant.add(parent)
        return cls(
            rows,
            relevant,
            siblings,
            support,
            Counter(
                (rows[sid]["kind"], excerpt)
                for sid, items in support.items()
                for excerpt in items
            ),
        )

    def repeated(self, sid):
        row = self.rows[sid]
        return len(self.siblings[row["parent_scope_id"], row["kind"], _label(row)]) > 1


def relevant_issues(row):
    return [issue for issue in row["issues"] if issue["code"] in CONDITION_REVIEW_CODES]


def _shared_support(before, after, old, new):
    kind = before.rows[old]["kind"]
    old_items, new_items = before.support[old], after.support[new]
    same_label = _label(before.rows[old]) == _label(after.rows[new])
    return [
        (old_items[excerpt][0], new_items[excerpt][0])
        for excerpt in sorted(old_items.keys() & new_items.keys())
        if before.support_counts[kind, excerpt]
        == after.support_counts[kind, excerpt]
        == 1
        and (same_label or (old_items[excerpt][1] and new_items[excerpt][1]))
    ]


def match_scopes(before, after):
    """Pair evidence-backed correspondences without matching repeated labels by position."""
    matches = {}
    claimed = set()

    def pair(old, new, basis, citations=()):
        matches[old] = (new, basis, citations)
        claimed.add(new)

    while True:
        count = len(matches)
        for old, row in before.rows.items():
            parent = row["parent_scope_id"]
            if old in matches or (parent and parent not in matches):
                continue
            target_parent = matches[parent][0] if parent else None
            if row["kind"] == "document" and not parent:
                # The document wrapper represents the canonical URL.
                candidates = [
                    sid
                    for sid, item in after.rows.items()
                    if item["kind"] == "document"
                ]
            else:
                candidates = after.siblings.get(
                    (target_parent, row["kind"], _label(row)), []
                )
            if (
                len(candidates) == 1
                and candidates[0] not in claimed
                and not before.repeated(old)
            ):
                new = candidates[0]
                basis = (
                    "history_key"
                    if row["offer_key"] == after.rows[new]["offer_key"]
                    else "unique_label_under_matched_parent"
                )
                pair(old, new, basis)

        options = defaultdict(list)
        reverse = Counter()
        for old, row in before.rows.items():
            if old in matches or old not in before.relevant:
                continue
            for new, candidate in after.rows.items():
                if (
                    new in claimed
                    or new not in after.relevant
                    or row["kind"] != candidate["kind"]
                ):
                    continue
                if citations := _shared_support(before, after, old, new):
                    options[old].append((new, citations))
                    reverse[new] += 1
        for old, candidates in options.items():
            if len(candidates) == 1 and reverse[candidates[0][0]] == 1:
                new, citations = candidates[0]
                pair(old, new, "unique_shared_clause", citations)
        if len(matches) == count:
            break

    removed = [
        sid for sid in before.rows if sid in before.relevant and sid not in matches
    ]
    added = [sid for sid in after.rows if sid in after.relevant and sid not in claimed]
    ambiguous_old, ambiguous_new = set(), set()
    for old in removed:
        row = before.rows[old]
        parent = row["parent_scope_id"]
        for new in added:
            candidate = after.rows[new]
            if row["kind"] == candidate["kind"] and (
                _label(row) == _label(candidate)
                or (
                    parent in matches
                    and matches[parent][0] == candidate["parent_scope_id"]
                )
                or before.support[old].keys() & after.support[new].keys()
            ):
                ambiguous_old.add(old)
                ambiguous_new.add(new)
    return matches, removed, added, ambiguous_old, ambiguous_new
