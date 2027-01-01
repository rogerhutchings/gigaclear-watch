"""Read-only eligibility inventory, summary and evidence explanations."""

import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from xml.etree.ElementTree import Element

from ..evidence import read_content_version, read_structural_snapshot
from ..parsing import STRUCTURAL_VERSION
from .classification import classify
from .eligibility import EXTRACTOR_VERSION, extract_eligibility
from .observations import SUCCESSFUL_CHECKS, structural_links
from .runner import (
    _identity_key,
    _prepare_evidence,
    _source_state_sha256,
    _validate_archive,
)


def _retained(db, has_snapshots):
    for rowid, url, digest, captured, raw_sha in db.execute(
        "SELECT rowid,url,digest,captured,raw_sha256 FROM versions ORDER BY url,digest,rowid"
    ):
        yield (
            {
                "url": url,
                "kind": "content_version",
                "digest": digest,
                "captured": captured,
                "raw_sha256": raw_sha,
                "identity_row_id": rowid,
                "reader": read_content_version,
                "reader_key": (url, digest),
            },
            {},
        )
    if has_snapshots:
        for sid, url, version, fingerprint, captured, raw_sha, digest in db.execute(
            """
            SELECT id,url,fingerprint_version,fingerprint,captured,raw_sha256,version_digest
            FROM structural_snapshots ORDER BY url,fingerprint_version,fingerprint,id
            """
        ):
            yield (
                {
                    "url": url,
                    "kind": "structural_snapshot",
                    "fingerprint_version": version,
                    "fingerprint": fingerprint,
                    "captured": captured,
                    "raw_sha256": raw_sha,
                    "reader": read_structural_snapshot,
                    "reader_key": (sid,),
                },
                {"snapshot_id": sid, "version_digest": digest},
            )


def _source_record(metadata, extra, key, status, detail):
    return {
        "evidence_key": key,
        "kind": metadata["kind"],
        "captured_at": metadata["captured"],
        "raw_sha256": metadata["raw_sha256"],
        "content_digest": metadata.get("digest"),
        "fingerprint": metadata.get("fingerprint"),
        "fingerprint_version": metadata.get("fingerprint_version"),
        "verification_status": status,
        "detail": detail,
        **extra,
    }


def _result(url, evidence, *, title=None, category=None, outcome, detail=None):
    return {
        "url": url,
        "document_key": _identity_key("gigaclear-watch/document/v1", url),
        "title": title,
        "primary_category": category,
        "outcome": outcome,
        "detail": detail,
        "response_id": None,
        "evidence": [evidence] if evidence else [],
        "scopes": [],
        "conditions": [],
        "timings": [],
        "issues": [],
    }


def _collect_results(db, has_snapshots):
    responses = {}
    unprocessed = []
    unsupported = {}
    observed_urls = set()
    for metadata, extra in _retained(db, has_snapshots):
        url = metadata["url"]
        observed_urls.add(url)
        key, status, detail, parsed = _prepare_evidence(db, **metadata)
        evidence = _source_record(metadata, extra, key, status, detail)
        if status != "verified":
            unprocessed.append(
                _result(url, evidence, outcome="unavailable", detail=detail)
            )
            continue
        identity = (url, metadata["raw_sha256"])
        if parsed is None:
            evidence["detail"] = (
                f"Unsupported structural fingerprint version {metadata['fingerprint_version']}."
            )
            unsupported.setdefault(identity, []).append(evidence)
            continue
        if identity in responses:
            responses[identity]["evidence"].append(evidence)
            continue
        title, _, _, _, tree = parsed
        classification = classify(url, title, tree)
        category = classification.primary.label
        response_id = _identity_key(
            "gigaclear-watch/eligibility-response/v1", *identity
        )
        result = _result(
            url, evidence, title=title, category=category, outcome="completed"
        )
        result["response_id"] = response_id
        if isinstance(tree, Element):
            result["outcome"] = "not_substantive"
            result["detail"] = "Discovery or navigation response."
        else:
            extraction = extract_eligibility(
                tree,
                body_key=response_id,
                evidence_key=key,
                title=title,
                category=category,
            )
            result.update(asdict(extraction))
            if category == "navigation" and not (
                extraction.conditions or extraction.timings
            ):
                result["outcome"] = "not_substantive"
                result["detail"] = "Navigation response with no supported clauses."
        responses[identity] = result

    for identity, records in unsupported.items():
        if identity in responses:
            responses[identity]["evidence"].extend(records)
        else:
            result = _result(
                identity[0],
                None,
                outcome="unsupported",
                detail=records[0]["detail"],
            )
            result["response_id"] = _identity_key(
                "gigaclear-watch/eligibility-response/v1", *identity
            )
            result["evidence"] = records
            responses[identity] = result

    for (url,) in db.execute("SELECT DISTINCT url FROM checks ORDER BY url"):
        if url not in observed_urls:
            unprocessed.append(
                _result(
                    url,
                    None,
                    outcome="unavailable",
                    detail="No retained response evidence for this URL.",
                )
            )
    return sorted(
        (*responses.values(), *unprocessed),
        key=lambda row: (
            str(row["url"]),
            row["response_id"] or "",
            row["evidence"][0]["evidence_key"] if row["evidence"] else "",
        ),
    )


def _check_observations(db, results, has_snapshots):
    """Attribute checks by digest or snapshot; only the latter selects a body."""
    content = {}
    snapshots = {}
    for result in results:
        for evidence in result["evidence"]:
            if evidence["kind"] == "content_version":
                content[result["url"], evidence["content_digest"]] = evidence[
                    "evidence_key"
                ]
            else:
                snapshots[evidence["snapshot_id"]] = result, evidence

    links = {}
    issues = []
    for link in structural_links(db) if has_snapshots else ():
        problems = tuple(link.problems())
        links[link.check_id] = (link, bool(problems))
        issues.extend(
            {
                "check_id": link.check_id,
                "snapshot_id": link.snapshot_id,
                "url": link.check_url if link.check_exists else link.snapshot_url,
                "code": code,
                "detail": detail,
            }
            for code, detail in problems
        )

    observations = []
    for check_id, checked, url, status, digest in db.execute(
        "SELECT id,checked,url,status,digest FROM checks ORDER BY id"
    ):
        link, invalid = links.get(check_id, (None, False))
        successful = status in SUCCESSFUL_CHECKS
        content_key = content.get((url, digest)) if successful and digest else None
        row = {
            "check_id": check_id,
            "url": url,
            "observed_at": checked,
            "check_status": status,
            "content_digest": digest if successful else None,
            "content_evidence_key": content_key,
            "content_basis": "content_digest"
            if successful and digest is not None
            else None,
            "linked_snapshot_id": link.snapshot_id if link else None,
            "structure_status": "not_recorded" if successful else "not_applicable",
            "structural_evidence_key": None,
            "structural_changed": None,
            "response_id": None,
            "response_basis": None,
        }
        if invalid:
            row["structure_status"] = "invalid_link"
        elif link:
            result, evidence = snapshots[link.snapshot_id]
            row["structural_evidence_key"] = evidence["evidence_key"]
            row["structural_changed"] = link.changed
            if evidence["verification_status"] != "verified":
                row["structure_status"] = "unverified_snapshot"
                issues.append(
                    {
                        "check_id": check_id,
                        "snapshot_id": link.snapshot_id,
                        "url": url,
                        "code": "structural_observation_unverified_snapshot",
                        "detail": evidence["detail"],
                    }
                )
            elif evidence["fingerprint_version"] != STRUCTURAL_VERSION:
                row["structure_status"] = "unsupported_fingerprint"
            else:
                row["structure_status"] = "observed"
                row["response_id"] = result["response_id"]
                row["response_basis"] = "representative_snapshot_body"
        if successful and digest is not None and content_key is None:
            issues.append(
                {
                    "check_id": check_id,
                    "snapshot_id": None,
                    "url": url,
                    "code": "observation_without_retained_content_version",
                    "detail": f"Observation {check_id} references content digest {digest} without a retained version body.",
                }
            )
        observations.append(row)
    return observations, sorted(
        issues, key=lambda issue: (issue["check_id"], issue["code"])
    )


def _coverage(results):
    outcomes = Counter(result["outcome"] for result in results)
    records = Counter(e["kind"] for result in results for e in result["evidence"])
    verified = Counter(
        e["kind"]
        for result in results
        for e in result["evidence"]
        if e["verification_status"] == "verified"
    )
    conditions = Counter()
    by_kind = Counter()
    timing_kinds = Counter()
    issue_codes = Counter()
    definitions = []
    content_versions = set()
    for result in results:
        for condition in result["conditions"]:
            conditions[condition["state"]] += 1
            by_kind[condition["kind"]] += 1
            if (
                condition["kind"] == "disconnection_wait"
                and condition["state"] == "explicit"
            ):
                definitions.append(condition)
                content_versions.update(
                    e["evidence_key"]
                    for e in result["evidence"]
                    if e["kind"] == "content_version"
                )
        timing_kinds.update(timing["kind"] for timing in result["timings"])
        issue_codes.update(issue["code"] for issue in result["issues"])
    return {
        "distinct_urls": len({result["url"] for result in results}),
        "retained_evidence": dict(records),
        "verified_evidence": dict(verified),
        "result_outcomes": {
            outcome: outcomes[outcome]
            for outcome in (
                "completed",
                "not_substantive",
                "unsupported",
                "unavailable",
            )
        },
        "completed_with_conditions": sum(
            result["outcome"] == "completed" and bool(result["conditions"])
            for result in results
        ),
        "completed_without_conditions": sum(
            result["outcome"] == "completed" and not result["conditions"]
            for result in results
        ),
        "deduplicated_verified_records": sum(
            len(result["evidence"]) - 1 for result in results if result["response_id"]
        ),
        "condition_states": {
            state: conditions[state]
            for state in ("explicit", "inherited", "unspecified", "ambiguous")
        },
        "condition_kinds": dict(by_kind),
        "timing_kinds": dict(timing_kinds),
        "review_issue_codes": dict(issue_codes),
        "results_with_review_issues": sum(bool(result["issues"]) for result in results),
        "explicit_definitions": len(definitions),
        "content_versions_with_explicit_definitions": len(content_versions),
        "definition_semantic_groups": len(
            {condition["semantic_key"] for condition in definitions}
        ),
    }


def eligibility_inventory(path):
    """Read a consistent archive snapshot and build a reusable in-memory inventory."""
    source = path.expanduser().resolve(strict=True)
    with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        has_snapshots = _validate_archive(db)
        state = _source_state_sha256(db)
        results = _collect_results(db, has_snapshots)
        observations, issues = _check_observations(db, results, has_snapshots)
        coverage = _coverage(results)
        coverage["observation_structure_status"] = dict(
            Counter(row["structure_status"] for row in observations)
        )
        coverage["observation_issue_codes"] = dict(
            Counter(issue["code"] for issue in issues)
        )
        return {
            "extractor_version": EXTRACTOR_VERSION,
            "source_archive_id": f"sha256:{state}",
            "coverage": coverage,
            "results": results,
            "observations": observations,
            "observation_issues": issues,
        }


def _summary(inventory):
    c = inventory["coverage"]
    print(f"Source archive: {inventory['source_archive_id']}")
    print(f"Extractor: {inventory['extractor_version']}")
    print(f"Distinct URLs: {c['distinct_urls']}")
    for label in (
        "retained_evidence",
        "verified_evidence",
        "result_outcomes",
        "condition_states",
        "condition_kinds",
        "timing_kinds",
        "review_issue_codes",
        "observation_structure_status",
        "observation_issue_codes",
    ):
        print(f"\n{label.replace('_', ' ').capitalize()}")
        for name, count in sorted(c[label].items()):
            print(f"  {name}: {count}")
    print(f"\nCompleted with conditions: {c['completed_with_conditions']}")
    print(f"Completed without conditions: {c['completed_without_conditions']}")
    print(f"Verified records deduplicated: {c['deduplicated_verified_records']}")
    print(f"Explicit disconnection definitions: {c['explicit_definitions']}")
    print(
        f"Content versions with explicit definitions: {c['content_versions_with_explicit_definitions']}"
    )
    print(f"Normalised definition groups: {c['definition_semantic_groups']}")
    print(f"Results requiring interpretation review: {c['results_with_review_issues']}")
    for result in inventory["results"]:
        if result["outcome"] in {"unsupported", "unavailable"}:
            print(f"  [{result['outcome']}] {result['url']} | {result['detail']}")
        for issue in result["issues"]:
            print(f"  [{issue['code']}] {result['url']} | {issue['detail']}")

    for issue in inventory["observation_issues"]:
        print(f"  [{issue['code']}] check #{issue['check_id']} | {issue['detail']}")


def _cite(citation, indent):
    print(f"{indent}{citation['location']} | {citation['excerpt']}")
    print(f"{indent}{citation['evidence_key']}")


def _explain(result, observations):
    print(f"{result['title'] or result['url']} [{result['outcome']}]")
    print(f"  URL: {result['url']}")
    print(f"  Document: {result['document_key']}")
    if result["detail"]:
        print(f"  {result['detail']}")
    for evidence in result["evidence"]:
        print(f"  {evidence['kind']}: {evidence['evidence_key']}")
        print(
            f"    {evidence['verification_status']} | captured {evidence['captured_at']}"
        )
        print(f"    Raw SHA-256: {evidence['raw_sha256']}")
        digest_level = evidence["kind"] == "content_version"
        key_field = (
            "content_evidence_key" if digest_level else "structural_evidence_key"
        )
        checks = [
            row for row in observations if row[key_field] == evidence["evidence_key"]
        ]
        if checks:
            basis = "content digest" if digest_level else "structural snapshot link"
            latest = checks[-1]
            print(
                f"    Last {basis} check: #{latest['check_id']} at {latest['observed_at']}"
            )
    if not result["conditions"] and result["outcome"] == "completed":
        print("  No supported conditions found.")
    parents = {}
    for scope in result["scopes"]:
        parents[scope["scope_id"]] = depth = (
            parents.get(scope["parent_scope_id"], 0) + 1
        )
        indent = "  " * depth
        print(f"\n{indent}{scope['kind']} | {scope['label']}")
        _cite(scope["anchor"], indent + "  ")
        for day in scope["dates"]:
            fields = {key: value for key, value in day.items() if key != "citation"}
            print(
                f"{indent}  Date | {json.dumps(fields, ensure_ascii=False, sort_keys=True)}"
            )
            _cite(day["citation"], indent + "    ")
        for condition in (*result["conditions"], *result["timings"]):
            if condition["scope_id"] != scope["scope_id"]:
                continue
            label = "Timing" if condition in result["timings"] else "Eligibility"
            print(
                f"{indent}  {label} [{condition['state']}] {condition['kind']} | {condition['subject']}"
            )
            if condition["value"] is not None:
                print(
                    f"{indent}    {json.dumps(condition['value'], ensure_ascii=False, sort_keys=True)}"
                )
            if condition["source_condition_id"]:
                print(
                    f"{indent}    Source condition: {condition['source_condition_id']}"
                )
            for citation in condition["citations"]:
                _cite(citation, indent + "    ")
        for issue in result["issues"]:
            if issue["scope_id"] == scope["scope_id"]:
                print(f"{indent}  Review [{issue['code']}] {issue['detail']}")
                for citation in issue["citations"]:
                    _cite(citation, indent + "    ")


def eligibility_report(path, *, export=False, explain=None):
    inventory = eligibility_inventory(path)
    if export:
        print(json.dumps(inventory, ensure_ascii=False, sort_keys=True, indent=2))
    elif explain is None:
        _summary(inventory)
    else:
        matches = [
            result
            for result in inventory["results"]
            if explain in (result["url"], result["document_key"], result["response_id"])
            or any(
                explain == evidence["evidence_key"] for evidence in result["evidence"]
            )
        ]
        if not matches:
            raise ValueError(f"No matching document or eligibility evidence: {explain}")
        for result in matches:
            _explain(result, inventory["observations"])
        urls = {result["url"] for result in matches}
        for issue in inventory["observation_issues"]:
            if issue["url"] in urls:
                print(f"  Observation review [{issue['code']}] {issue['detail']}")
