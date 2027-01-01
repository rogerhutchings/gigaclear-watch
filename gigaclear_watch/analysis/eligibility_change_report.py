"""CLI views of the offline eligibility change history."""

import json

from .eligibility_changes import eligibility_changes
from .eligibility_history_report import _citation, _value, _words


def _summary(summary, heading):
    checks = summary["source_checks"]
    records = summary["records"]
    pairs = summary["comparable_pairs"]
    counts = summary["categories"]
    print(f"\n## {heading}")
    print(f"  {checks} source checks across {summary['observed_urls']} URLs")
    print(
        f"  {summary['verified_structural_checks']}/{checks} checks have verified HTML structure"
    )
    print(
        f"  {summary['interpreted_structural_checks']}/{checks} checks have interpreted HTML "
        f"structure across {summary['interpreted_urls']} URLs"
    )
    print(f"  {counts['baseline']}/{checks} checks establish an initial baseline")
    print(f"  {pairs}/{checks} checks have an earlier comparable observation")
    for key in (
        "repeated_equivalent",
        "representative_response_changed",
        "non_semantic_change",
        "semantic_change",
        "statement_change",
        "scope_change",
        "reversion",
    ):
        print(f"  {counts[key]}/{pairs} comparable pairs | {_words(key)}")
    print(
        f"  {summary['substantive_transitions']}/{pairs} comparable pairs change eligibility wording, state or scope beyond equivalent edits"
    )
    print(
        f"  {summary['comparisons_spanning_gaps']}/{pairs} comparable pairs span an observation gap"
    )
    print(
        f"  {summary['baselines_preceded_by_gaps']}/{counts['baseline']} baselines follow earlier gaps"
    )
    print(f"  {counts['gap']}/{records} records are HTML observation gaps")
    for reason, count in summary["gap_reasons"].items():
        print(f"    {count}/{counts['gap']} gap records | {_words(reason)}")
    print(
        f"  {summary['gap_records_without_later_endpoint_in_selection']}/{counts['gap']} gap records "
        "have no later comparable endpoint in this selection"
    )
    print(f"  {counts['not_applicable']}/{checks} checks are XML sitemap observations")
    print(f"  {summary['review_records']}/{records} records carry review reasons")
    if not counts["representative_response_changed"]:
        print("  No representative response transitions observed in this selection.")


def _observation(label, row):
    if not row:
        return
    when = row["observed_at"] or "timestamp unavailable"
    status = row["check_status"] or _words(row["observation_status"])
    print(f"  {label} | check #{row['check_id']} | {when} | {status}")
    if row["structural_evidence_key"]:
        print(
            f"    Snapshot #{row['linked_snapshot_id']} | {row['structural_evidence_key']}"
        )
    if row["response_id"]:
        print(f"    Representative response | {row['response_id']}")
    elif row["content_digest"]:
        print(
            f"    Content digest | {row['content_digest']} | {row['content_evidence_key'] or 'retained evidence unavailable'}"
        )


def _scopes(label, rows):
    for row in rows:
        print(f"    {label} scope | {row['label']} | {_citation(row['anchor'])}")


def _conditions(label, conditions):
    if not conditions:
        print(f"    {label} | No extracted condition for this scope")
    for item in conditions:
        print(
            f"    {label} | {_words(item['kind'])} ({_words(item['subject'])}) | {item['state']} | {_value(item['value'])}"
        )
        for citation in item["citations"]:
            print(f"      {_citation(citation, wording=True)}")
        if item["source_condition_id"]:
            print(f"      Source occurrence | {item['source_condition_id']}")


def _history(record):
    after = record["after"]
    print(
        f"\n### Check #{after['check_id']} | {', '.join(map(_words, record['categories']))}"
    )
    print(f"  {record['url']}")
    print(f"  {record['change_id']}")
    _observation("Previous comparable", record["before"])
    _observation("Observed", after)
    if record["gap_reason"]:
        print(f"  Gap | {_words(record['gap_reason'])}")
    if record["gap_observations"]:
        print("  Intervening source references in check order")
        for gap in record["gap_observations"]:
            _observation(_words(gap["observation_status"]), gap)
    if (
        "representative_response_changed" in record["categories"]
        or record["gap_observations"]
    ) and (window := record["comparison_window"]):
        last = window["last_comparable_at"] or "unknown lower bound"
        print(
            f"  Observation bounds | after {last} | observed by {window['observed_by']}"
        )
    for field, label in (
        ("representative_reverts_to", "Earlier matching representative"),
        ("interpretation_reverts_to", "Earlier matching interpretation"),
    ):
        if earlier := record[field]:
            _observation(label, earlier)

    for change in record["scope_changes"]:
        details = ", ".join(map(_words, change.get("changes", ())))
        print(
            f"  {_words(change['category']).capitalize()} | {details or change['change_id']}"
        )
        _scopes("Before", change["before_scopes"])
        _scopes("After", change["after_scopes"])
        for left, right in change.get("matching_citations", ()):
            print(
                f"    Shared clause | {_citation(left, wording=True)} | {_citation(right)}"
            )
        if change["category"] != "scope_matched_with_changes":
            _conditions("Before", change["before_conditions"])
            _conditions("After", change["after_conditions"])
    for change in record["condition_changes"]:
        print(
            f"  {_words(change['category']).capitalize()} | {_words(change['kind'])} ({_words(change['subject'])})"
        )
        _scopes("Before", [change["before_scope"]])
        _scopes("After", [change["after_scope"]])
        if change["changed_fields"]:
            print(
                f"    Changed fields | {', '.join(map(_words, change['changed_fields']))}"
            )
        if change["occurrence_count_changed"]:
            print(
                f"    Clause occurrences | {len(change['before_conditions'])} to {len(change['after_conditions'])}"
            )
        _conditions("Before", change["before_conditions"])
        _conditions("After", change["after_conditions"])
    for issue in record["review_reasons"]:
        print(f"  Review [{_words(issue['code'])}] {issue['detail']}")
        for citation in issue.get("citations", ()):
            print(f"    {_citation(citation, wording=True)}")


def change_report(path, filters, mode):
    result = eligibility_changes(path, filters)
    if mode == "json":
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
        return
    title = (
        "Eligibility change summary"
        if mode == "summary"
        else "Eligibility change history"
    )
    print(f"# {title}")
    print(
        f"Archive | {result['source_archive_id']} | eligibility extractor {result['extractor_version']}"
    )
    print(
        "Comparisons use verified representative HTML for each URL in source check order."
    )
    print(
        "Observation bounds concern archived wording. The effective commercial date remains unknown."
    )
    print("A condition no longer stated records a difference in the retained terms.")
    print(
        "Categories can overlap. Scope and statement changes include differences in how a condition is expressed or assigned."
    )
    for key, value in result["filters"].items():
        if value:
            print(f"Filter | {_words(key)} = {value}")
    if any(result["filters"].values()):
        _summary(result["source_coverage"], "Whole archive")
    _summary(result["selection_summary"], "Selected observations")
    if mode == "history":
        for record in result["records"]:
            _history(record)
