# Gigaclear Watch

Personal archive of Gigaclear residential terms. Includes a reference catalogue from 27 December 2026. It lists pages, not verified offers. The first run builds your own local archive from the live website. The reference CSV cannot restore pages that have since been withdrawn.

## One collection on a Mac

From the extracted directory with `just` and `uv` installed, run

```sh
just          # List available recipes
just install  # Synchronise dependencies from uv.lock
just collect  # Run one live collection
just summary  # Show the latest collection counts
```

Open `data/catalogue.csv` to inspect the result. The first pass may take several minutes. Requests are sequential with at least one second between pages. Use `just watch` to keep running in the foreground, with a 12-hour wait after each pass. Use one collector per data directory.

`just summary` reads `data/archive.sqlite3` and reports new, changed, unchanged and failed checks, including the two discovery sources. When the pass has successful HTML structural observations, it also reports their total, how many had a comparable previous fingerprint, and how many established a baseline or followed a comparison gap. The summary counts HTML fingerprint changes and how many had an unchanged content digest. For passes with extended checks it also reports current and historical requests and historical targets marked unavailable. If a collection is in progress, the counts reflect the checks recorded so far in that pass. If there is no local archive or collection yet, the command reports that and exits successfully.

## Services Box

Run from the extracted project with `just` and Docker Compose. No exposed ports, DNS entries, API keys or reverse proxy are needed. This starts a separate archive from the Mac's.

```sh
docker compose config
just build
just up
just logs
```

The first pass runs at startup. Subsequent passes start 12 hours after each pass finishes. A restart triggers a fresh pass. Logs show errors and disappeared links. To copy the latest catalogue and stop safely if needed

```sh
docker compose cp collector:/data/catalogue.csv ./latest.csv
just down
```

The named archive volume holds /data/archive.sqlite3 and /data/catalogue.csv. `just down` preserves this volume. Keep a stable Compose project name. Back up the volume with the collector stopped. Removing the volume destroys the history. The Compose configuration has not been run on Services Box.

## Document discovery

The residential index and XML sitemap seed each pass. The collector checks direct residential terms children, then reads the main-content links of each direct child whose response passes validation, including unchanged responses. It resolves relative links against the referring URL and uses the first `<base href>` if it is a valid base. It follows at most one hop from a direct child. Requests reached only through extended discovery end traversal.

Automatic requests use HTTPS on `gigaclear.com` or `www.gigaclear.com`. The existing single-slug residential terms rule also applies to extended targets. Five exact additional paths qualify from the seeds or eligible child pages:

- `/legal/terms-and-conditions-for-residential-customers`
- `/legal/terms-and-conditions-for-residential-customers/smart-wifi-service-terms-and-conditions`
- `/help-support/in-contract-offer`
- `/legal/early-termination-charges`
- `/legal/charges-guide`

The collector requests each canonical URL once per pass. A shared limit of ten additional URLs covers the five paths and all second-hop or historical-only requests. Extended targets join the back of a persistent queue, ordered by URL when they join in the same pass. A recorded attempt moves a still-eligible target to the back. Deferred targets keep their place across restarts. As passes continue, a continuously eligible target gets a turn even when new targets arrive on every pass. The log reports checks and deferrals. Disappearance notices refer to prior direct listings and are emitted when both seeds succeeded. Seed content digests still use the original discovery rules.

`discovery_queue` stores one entry per eligible extended target at scheduling time. Recorded checks supply the attempt order, so the queue needs no separate attempt history. Direct targets and settled historical-only targets leave the queue when it is next scheduled. A renewed current link lets a removed target rejoin at the back. On upgrade, eligible targets enter the new queue together.

### Provenance and historical candidates

`discovery_links` records the referring URL, original `href` or sitemap `<loc>`, resolved destination, eligible canonical fetch URL, link text, source, and depth. It retains excluded and external references as evidence. An empty resolved destination marks an unresolvable URL. Identical source references share one row. The row can point to verified archive evidence by version digest or snapshot ID. `last_live_check_id` identifies the most recent live check that observed it. A reference is current for a pass when that check belongs to the pass, which starts with the index check. Older and archive-only references provide historical evidence. A source failure leaves its earlier references in the archive without making them current.

Historical discovery scans saved seed bodies and residential child bodies captured during a direct check, including supplemental structural snapshots. It uses the verified readers below and records each processed evidence item or evidence gap in `discovery_scans`. It reuses version bodies represented by linked snapshots and skips already scanned evidence. Historical links are attributed to the retained body. A live link can carry an observation ID even when that observation's exact response was discarded by the archive's deduplication. Pages without a saved response supply no historical links.

### Request outcomes

Extended requests use the same sequential pacing, timeout, and retries as direct requests. Transport failures and 5xx responses get up to three attempts with backoff. A historical-only target with a successful capture, a recorded 404 or 410, or a recorded redirect leaves the historical queue without a periodic retry. A current reference admits it again. Historical-only 404 and 410 checks have status `unavailable` and do not fail the pass. Other errors count as failures and remain eligible on later passes unless already settled. `http_outcomes` records HTTP error and redirect status codes and any `Location` header. Redirects end at the original request. Failed checks preserve previous captures.

## What is preserved

A newly linked page can appear between runs and vanish before the next one. Collection depends on retained or currently served links. Unlisted offers, PDFs, and client-rendered links can fall outside that coverage.

The `versions` table stores the first response body (gzip compressed) per URL and content digest. The digest uses the title and normalised main text, plus the sorted discovery targets for the two seed pages. The `checks` table records each observation, including reversions and failures. The catalogue reports these content versions and statuses. Previously discovered pages remain in the catalogue with their last check date even after disappearing. One-shot mode exits 1 for partial collection failure. Continuous mode logs errors and retries next cycle. There are no push alerts yet.

### Structural snapshots

HTML also has a versioned structural fingerprint. Version 1 hashes the normalised title and an ordered representation of the first `<main>`. It keeps text in context with headings, sections, paragraphs, explicit line breaks, preformatted text, nested lists, table rows and cells, spans, and link positions. It tracks element IDs and named anchors as potential fragment targets. Link destinations are resolved against the document URL and any HTML base URL, retaining destination queries and fragments. The model ignores comments, scripts, styles, templates, presentation and tracking attributes, transparent wrappers, and inconsequential whitespace. Its scope is the server-supplied HTML. JavaScript-rendered content, CSS layout, and redirect equivalence fall outside that scope. The XML sitemap continues to use XML parsing and the content digest.

`structural_snapshots` stores one representative original response per URL, fingerprint version, and fingerprint. A snapshot references a `versions` body when its raw hash matches. Otherwise it stores a supplemental gzip body. Equivalent observations reuse the same snapshot, and a reversion points back to its earlier snapshot. `structural_checks` links each successful HTML observation to its snapshot. Its `changed` field compares the fingerprint with that of the immediately preceding successful check. A `NULL` value marks a baseline or a gap in comparable history. Failed downloads and rejected documents create an error check without a snapshot.

Collection appends `HTML fingerprint changed` to its log line when the fingerprint changes. The summary's `HTML fingerprint changes` count includes text changes because the fingerprint tracks text in context. `Structural-only changes` counts the subset whose existing content status is `unchanged`. Catalogue columns, digests, and version counts retain their existing meanings.

On first collection after an upgrade, the archive builds structural baselines from saved HTML bodies and reuses their compressed data. A legacy check is linked only when its URL, digest, and timestamp identify the check that saved the body. Earlier unchanged checks and reversions whose bodies were discarded cannot recover their structural history. If the last successful check has no comparable fingerprint, the next successful HTML check establishes a fresh comparison point. A fingerprint algorithm upgrade also establishes a new comparison point. The collector enables SQLite foreign key enforcement on its writable connection before migration or collection transactions.

### Reading evidence

`read_content_version(db, url, digest)` returns the original response saved for that specific content version. `read_structural_snapshot(db, snapshot_id)` returns the representative original response for that fingerprint. Several content digests can share a structural snapshot, and several structural snapshots can occur under one content digest. A structural result's `version_digest` identifies the content version whose body it reuses. Supplemental bodies have `version_digest=None`. The timestamp belongs to the saved evidence and can predate observations that share it. An observation's link to a snapshot does not establish that its exact response bytes were retained.

Both readers verify the decompressed body against its recorded raw SHA-256, return `None` for an absent record, and raise `EvidenceError` when an existing record's body is missing or fails verification. The content reader also works with pre-migration archives.

After migration, this example selects a content version and the most recently observed structural snapshot for the July 2026 page in a read-only connection.

```python
import sqlite3
from contextlib import closing
from pathlib import Path

from gigaclear_watch.discovery import INDEX
from gigaclear_watch.evidence import read_content_version, read_structural_snapshot

url = INDEX + "/terms-and-conditions-july-2026"
with closing(sqlite3.connect("file:data/archive.sqlite3?mode=ro", uri=True)) as db:
    row = db.execute(
        "SELECT digest FROM versions WHERE url=? ORDER BY captured DESC LIMIT 1", (url,)
    ).fetchone()
    if row:
        version = read_content_version(db, url, row[0])
        Path("july-2026-content.html").write_bytes(version.body)

    row = db.execute(
        """
        SELECT sc.snapshot_id FROM checks c JOIN structural_checks sc ON sc.check_id=c.id
        WHERE c.url=? ORDER BY c.id DESC LIMIT 1
        """,
        (url,),
    ).fetchone()
    if row:
        snapshot = read_structural_snapshot(db, row[0])
        Path("july-2026-structure.html").write_bytes(snapshot.body)
```

## Verification

```sh
just check         # Run lint, format-check and test
just lint          # Lint with Ruff
just format-check  # Check Ruff formatting
just test          # Run pytest
just format        # Apply Ruff formatting
```

The reference catalogue follows a replay of the same saved inputs, so unchanged is expected. Of 70 child pages, 28 appeared in both sources and 42 in the sitemap alone. The two seed rows are additional. Check timestamps refer to ingestion, not publication. A future parser should treat gift cards, sales channels, eligibility and list prices separately.

## Offline evidence analysis

The collector discovers and captures documents. Offline analysis verifies retained evidence and classifies document versions through a read-only SQLite connection to the archive.

Run a full analysis rebuild and inspect its summary with:

```sh
just analyse
just analysis-summary
```

The defaults are `data/archive.sqlite3` and `data/analysis.sqlite3`. The CLI accepts `--archive PATH` and `--output PATH` to select other files. Running analysis always performs a full rebuild, so rerunning `just analyse` is the explicit rebuild operation. The summary command opens only the existing analysis database in read-only mode.

The analysis database contains:

- `analysis_runs`: source-state identity, implementation and schema versions, execution time, duration, and inventory metrics.
- `documents`: source URLs with stable URL-based keys, run provenance and latest seed listing status.
- `document_versions`: each retained URL and content digest, with a title from the verified response.
- `structural_snapshots`: each URL, fingerprint version and fingerprint, with the source `version_digest` relationship when present.
- `evidence`: one reference for every content version or structural snapshot, including raw SHA-256, source capture time, and verification result. Response bodies are not copied.
- `evidence_observations`: source check IDs and observation times associated with each valid retained evidence record. Each source check ID is paired with its source archive state identity.
- `classifications`: one primary category and optional secondary labels per verified content evidence key. Each assignment records its rule identifier and ruleset version.
- `classification_evidence`: source locations and short excerpts for the applied rules and any competing primary rules. These refer to the evidence key through the classification.
- `classification_review_issues`: unknown or ambiguous classifications scoped to a retained content version.
- `review_issues`: evidence integrity issues such as missing bodies or invalid observation relationships.

Content-version evidence and structural-snapshot evidence remain separate. A content version points to the original response saved for that digest. A structural snapshot points to its representative response, which can reuse a content-version body or have its own supplemental body. The rebuild inventories those source records independently; it does not make every version/snapshot combination. Reversions remain observations associated with the earlier digest or fingerprint. XML sitemap evidence is inventoried as a content version and is not assigned a structural fingerprint. Archives predating structural snapshots are supported.

Each analysis run records a source archive state ID: a SHA-256 over the source SQLite schema and logical table rows read inside one consistent transaction. That ID changes when the archive state changes and scopes its archive-local observation IDs. It is not part of document or evidence keys.

Document keys use a versioned document namespace and the archived source URL, so the key stays stable as the archive grows. Content evidence keys use their own namespace and include the source URL, content digest, recorded raw SHA-256, and a deterministic raw-body identity. Structural evidence keys use a separate namespace and include the source URL, fingerprint algorithm version, structural fingerprint, recorded raw SHA-256, and raw-body identity. The body identity is computed from decompressed retained bytes; if those bytes cannot be decompressed, a stable hash of the stored payload distinguishes them. Missing bodies use the remaining source metadata as a deterministic unavailable-evidence identity. Database-local IDs and capture timestamps are not sole identity inputs. Different response bodies stay distinct even if they have the same normalized digest or structural fingerprint. The separate namespaces keep content and structural evidence distinct when they share a body. Identical retained evidence can therefore keep the same keys across compatible archive copies, archive growth, and successive collections, while the run's source-state ID changes.

Malformed URLs, digests, fingerprints, algorithm versions, raw hashes, or capture timestamps produce corrupt evidence records and review issues; their bodies are not marked verified. For syntactically valid content digests, analysis also recomputes the existing digest from the verified body. For the current structural fingerprint version it recomputes and compares the fingerprint. A structural observation is associated with a snapshot only when both records exist, their URLs match, and the source check succeeded with a content digest. Missing checks or snapshots, URL mismatches, and failed checks become review issues and do not create evidence-observation links. The content digest is not compared with the snapshot's `version_digest`, because one structural fingerprint can validly represent observations with different content digests. Source check IDs are stored only alongside the source archive state ID that scopes them. Capture timestamps remain archive provenance, not publication dates or promotion validity periods.

The summary metrics mean:

- **Source URLs**: distinct non-null URLs in checks, retained versions, and structural snapshots.
- **Retained content versions** and **structural snapshots**: source archive records, including records whose body is missing or corrupt.
- **Distinct retained response bodies**: unique raw SHA-256 values among successfully verified evidence records. Reused bodies count once.
- **Verified evidence records**: content-version and structural-snapshot records whose retained bytes passed the existing raw SHA-256 verification reader.
- **Missing evidence records**: source records whose body is absent.
- **Corrupt evidence records**: source records whose body cannot be decompressed or does not match its recorded SHA-256, including inconsistent referenced-body metadata.
- **Review issues**: missing/corrupt evidence, observations that reference missing retained evidence, and structural links with a missing check/snapshot, different check and snapshot URLs, or unsuccessful checks.
- **Classification review issues**: versions with no matching primary rule or conflicting primary rules at the same precedence.
- **Processing duration**: time spent reading/verifying source records and populating the derived database, in milliseconds. It excludes final validation and publication, and can differ between otherwise identical runs.

A rebuild writes a temporary SQLite database in the destination directory and checks SQLite integrity and foreign keys before atomically publishing it. Schema version 3 stores classifications by content version. Older recognized analysis databases can be replaced by a full rebuild. If evidence integrity issues occur, the completed database is still published and the rebuild exits 2. Otherwise the rebuild exits 0, including when some classifications need review. Invalid sources, unsafe paths and failed validation exit 1 and preserve the previous analysis database. A valid archive with the required schema and no rows produces an empty analysis database.

The source and output cannot resolve to the same file, including symlink and hard-link aliases. An existing unrelated file or SQLite database is never overwritten. Existing SQLite sidecars on the destination prevent publication so SQLite cannot combine an old sidecar with the replacement. No unique manual corrections belong in this disposable database; future reviewed corrections must be stored separately before they are introduced.

### Document classification

The rebuild applies a versioned set of rules to the verified original response for each retained content version, including XML sitemap evidence. Structural snapshots remain available as representative evidence and do not produce additional document classifications. Missing and corrupt content is shown as uninspected when no verified version is available.

The rules combine the title or a main heading with relevant wording from the page. Links to other terms help identify directories. Terms that govern the service itself, such as supply clauses and references to an order confirmation, distinguish residential contracts from campaign pages. Dedicated schemes outrank general offer formats. An explicitly exclusive or targeted headline supported by substantive offer terms takes precedence over a monthly campaign, even when the headline includes a month. A monthly campaign can contain its own voucher or reactivation sections. Equally ranked primary categories produce an ambiguous review issue and an `unknown` primary category. A version that matches no primary rule also receives `unknown` and a review issue. Explanations cite the stable content evidence key, the ruleset version, rule identifiers, and short excerpts from headings, body text or other relevant locations.

Secondary labels describe material present in a document. They can include examples, conditions for a subsection, or exclusions. For example, July 2026 is a monthly campaign with telephone sales wording in its reactivation section. The switching credit label covers a bill credit tied to an existing broadband contract or a zero-price period tied to that contract's end. Black Friday requires explicit wording. A targeted label describes how the offer is presented. Eligibility restrictions, waiting periods and prices require separate analysis.

```sh
just classifications
just documents
just documents --category monthly_campaign --label reactivation
just documents --review
just documents --history
just documents --csv > classification-inventory.csv
just explain-document 'https://www.gigaclear.com/residential-terms-conditions/terms-and-conditions-july-2026'
```

These reports read only the derived database. Use `--output PATH` with any report to read another analysis database. By default, each URL shows the verified content version with the latest successful observation in collector check order. A later observation of an older digest returns that version to the top. A verified capture without a matching observation is a fallback. `--history` includes all retained content versions, including unverified rows, and lets `explain-document` inspect prior versions by URL or by content evidence key. Classification summary counts and category or label filters use the selected versions. The review filter includes classification issues in that selection and evidence integrity issues attached to the URL.

Listing status uses direct references from the latest pair of successful seed checks. The analysis uses live discovery links tied to those exact checks when available. It can also read a verified structural snapshot linked to the check or a verified original response captured by it. Link resolution includes valid HTML base URLs and all approved discovery paths. An older capture can share the latest seed digest even when those links differ. This can leave listing status unknown in legacy archives or after a failed or incomplete seed pass. A formerly listed URL absent from a verified current pair is marked `no_longer_listed`. A page linked only by a campaign can be `outside_seed_list`. Listing status is current to the archive state and applies even when viewing historical versions.

### Reviewed classification regression dataset

[The reviewed fixture](tests/fixtures/reviewed_classifications.csv) records the primary category for each of the 78 content versions reviewed under ruleset 1.1.0. The key is the canonical URL plus the normalized content digest. Required and forbidden labels are space-separated lists of selected, independently reviewed expectations. A blank list leaves those labels unconstrained. The baseline ruleset records when the expectation was reviewed and may differ from the version under test.

```sh
just classification-regression data/archive.sqlite3
just classification-regression ~/Backups/gigaclear-watch/gc-04d-2026-12-30.sqlite3 --strict
```

The command reads the supplied archive in read-only mode and runs the current analysis into a temporary database. It compares every retained content version with its exact fixture key, including historical versions. An absent, corrupt or missing body is reported as unavailable. Other retained versions are listed as unreviewed, including newer versions of known URLs. They do not affect the result for a reviewed version.

Exit status 0 means the covered expectations passed. Older archives can pass with partial coverage. Exit status 1 means a primary classification or reviewed label regressed. Exit status 2 means the command could not run, no reviewed evidence was verifiable, or `--strict` found incomplete fixture coverage. Unreviewed versions are informational in either mode. The ordinary test suite validates the fixture and exercises the command with synthetic archives.

To amend the fixture, locate the exact URL and digest in `just documents --history --csv` and inspect the archived evidence and rationale for that version. Review the expected primary category and any specific label requirements. Add or edit the corresponding CSV row, recording the reviewed ruleset and any rationale in `review_notes`. A newly reviewed digest gets its own row, preserving earlier reviewed versions of that URL. Check the fixture diff and rerun the regression command against an archive containing the reviewed evidence. Expectations are maintained manually.

### Eligibility extraction

These commands read the retained responses in `data/archive.sqlite3` directly. They
use the analysis package's verified evidence readers and do not require a derived
analysis database. Use `--archive PATH` to select a backup. Each report includes
all retained versions.

```sh
just eligibility
just eligibility --archive ~/Backups/gigaclear-watch/gc-04d-2026-12-30.sqlite3
just explain-eligibility https://www.gigaclear.com/residential-terms-conditions/terms-and-conditions-july-2026
just eligibility-json --archive data/archive.sqlite3 > eligibility.json
```

The explanation also accepts a document key, response ID, content evidence key
or structural evidence key. Each result includes the response outcome, capture
timestamps, document and offer scopes, conditions, dated evidence and review issues. The same raw body for one canonical URL is extracted once.
All of its verified evidence identities are attached. Supplemental structural
bodies with different bytes are inspected in their own right. A completed result
can have zero conditions. Non-substantive navigation or discovery, unsupported
structures, and unavailable evidence have separate outcomes.

The JSON separates eligibility `conditions` from related `timings`, such as
switching proof and reward claim deadlines. Conditions show `explicit`,
`inherited`, `unspecified`, or `ambiguous` state. A null waiting value means
the evidence does not establish a determinable interval. An inherited condition
links to the shared clause. An ambiguous condition can point to a candidate
without taking on its value. Campaign dates carry their scope, precision and
basis independently of capture and observation times. Clock expressions from
the terms are preserved, including their stated time zone and any incomplete
time such as “5 o’clock.” Month headings stay at month precision.

Occurrence IDs use the canonical URL and verified raw body identity, anchored
block and scoped condition. This preserves identity if a backup retains another
evidence alias for the same body. The checks and structural snapshot IDs identify
source observations within that archive. Semantic keys compare normalized
condition values independently of punctuation, capture and campaign.

The JSON records each source check once in top-level `observations`.
`content_digest` and `content_evidence_key` identify digest-level evidence.
A usable structural link identifies its snapshot and selects a `response_id`
with `response_basis: "representative_snapshot_body"`. The raw body belongs to
the snapshot's retained capture. Multiple checks can share that structure
without preserving the exact HTTP response from each check. A content-only
check retains its digest and has `structure_status: "not_recorded"` and a null
`response_id`. A failed check retains its check status and has no response
attribution. Invalid links, unverified snapshot bodies and unsupported
fingerprints have distinct structure statuses. `observation_issues` records
invalid links and missing or unverified evidence.

The extractor recognizes the clause and heading patterns in the reviewed GC-05a
evidence. A waiting value requires the complete supported definition.
Negations, alternative routes, additional qualifications and detected
cross-block continuations produce cited review issues when the operative
definition cannot be interpreted safely. The extractor handles the reviewed
clause families and flags unfamiliar definition wording recognized by its
candidate patterns. It does not resolve arbitrary legal cross-references or
determine eligibility for a person.
The checked-in [eligibility fixtures](tests/fixtures/reviewed_eligibility.json)
contain reviewed archive excerpts with their source URL and digest. Synthetic
tests cover changes in wording and structure. To verify a full archive, run the
JSON export and compare the explicit definition occurrences with the reviewed
source. The GC-05a backup contains 22 across 20 content versions in one semantic
group.

### Historical eligibility reports

The history commands run against the source archive in read-only mode. They use
the same verified responses and check inventory as `just eligibility`. They
accept `--archive PATH` and default to `data/archive.sqlite3`.

```sh
just eligibility-timeline
just eligibility-insights --archive ~/Backups/gigaclear-watch/gc-04d-2026-12-30.sqlite3
just reactivation-history --from 2025-12 --to 2027-01
just eligibility-timeline-json --offer-type voucher --condition-state inherited > timeline.json
```

The corresponding analysis CLI options are `--eligibility-timeline`,
`--eligibility-insights`, `--reactivation-history`, and
`--eligibility-timeline-json`. All four support `--from` and `--to` with
`YYYY`, `YYYY-MM` or `YYYY-MM-DD`, `--offer-type`, and `--condition-state`.
The state filter applies to the disconnection wait for the scope. Use
`explicit`, `inherited`, `unspecified`, `ambiguous`, or `not_assessed`.
The last state identifies scopes with no extracted disconnection condition to
summarise. An unspecified interval has no numeric value. A scope with
conflicting definitions is ambiguous even when each clause can be read on its
own. Reactivation can be selected as an offer type, including a voucher tier
that requires reactivation.

The timeline keeps three independent calendars.

- Offer scope entries are ordered by period evidence. A dated clause takes
  precedence over a month in the heading. If a section or tier has no period of
  its own, it can appear in the dating context of its parent or campaign. This
  context describes where the wording was found. It does not establish the
  section's applicability throughout the period. Missing years, month precision,
  clock wording, inferred components, and boundary wording are retained.
- Document editions, deadlines, cutoffs, events and relevant non-campaign
  terms appear separately with their own citations.
- Archive captures come from retained evidence and are ordered by capture
  timestamp. Subsequent checks appear in source check-ID order. A verified
  structural check links to a representative snapshot body. Digest-only checks
  do not select a response or apply that response's offer scopes to the check.
  XML sitemap checks have no applicable HTML comparison.

Date filters use calendar overlap at the recorded precision. A month can match
any day within that month. A single dated boundary can match the boundary's
calendar interval. It does not create an open-ended range. Unresolved or undated
items appear in unfiltered history. Capture and check coverage uses the whole
source archive. The reactivation report shows detailed provenance for the
relevant URLs.

A campaign record groups all retained versions of a canonical campaign URL.
An offer scope tracks a heading or tier within a document. The history matches
the campaign root across versions and matches child scopes by their labelled
path and occurrence within that path. A renamed or moved scope may have a
different history key. Separate URLs and overlapping labels can refer to
related offers, so the reported campaign denominator measures archive records.
Each explicit definition is counted at its location in a retained response.
Repeated clauses remain visible, equivalent wording shares a semantic group,
and inherited conditions carry the source clause ID.

The JSON export keeps `offer_scopes`, `dated_terms`, `captures`, and
`observations` as separate collections. It includes the archive fingerprint,
applied filters, evidence keys, response IDs, original clause excerpts,
block locations, and review issues. Use an evidence key or response ID with
`just explain-eligibility --archive PATH KEY` to retrieve the archived
extraction and all its evidence aliases.

The earliest dated example concerns the retained terms and their stated
campaign dates. The archive does not establish when the wording first appeared
on the website, whether it applied throughout the campaign, or when Gigaclear
adopted any company-wide policy. The history inherits the extractor's coverage
of recognised clause families and cannot recover discarded response bodies.

### Historical eligibility change detection

Run the change reports against a local archive. They read the source SQLite
database in read-only mode and derive the report in memory.

```sh
just eligibility-change-summary --archive ~/Backups/gigaclear-watch/gc-04d-2026-12-30.sqlite3
just eligibility-changes --url https://www.gigaclear.com/residential-terms-conditions/terms-and-conditions-july-2026
just eligibility-changes-json --from 2026-12-27 --to 2026-12 --change-category semantic_change > changes.json
```

The analysis CLI options are `--eligibility-changes`,
`--eligibility-change-summary` and `--eligibility-changes-json`. All three
accept `--archive PATH`, `--url` for an exact canonical URL, `--from` and
`--to` for UTC observation dates, `--change-category`, and
`--review-status required|clear`. Date filters accept `YYYY`, `YYYY-MM`,
or `YYYY-MM-DD`. The filters select records by the later check after the
full archive has been compared. A filtered record keeps its preceding
observation, cited evidence and intervening gaps.

Each URL has its own sequence in source check-ID order. The first verified,
interpreted structural observation establishes a baseline. A subsequent
observation can repeat the representative response or select another one.
The report tracks returns to a previously observed representative response
and returns to a determinate interpretation on that URL. The JSON identifies
the earlier observation in either case. A repeated observation after a gap
establishes equivalence at the two endpoints. The intervening history
remains unknown.

Digest-only checks, failed checks, invalid links and unverified responses
are gaps in the comparable HTML sequence. XML sitemap checks have no
applicable HTML comparison. A comparison across gaps lists the intervening
source check references in order. Where timestamps support it, the interval
runs after the last comparable check through the next comparable check.
The interval describes observed wording. It supplies no exact publication
or effective campaign date. If the source clock reverses or the timestamps
are incomplete, the report retains check order and flags the interval for
review.

Categories can overlap. `semantic_change` identifies a difference in
determinate values in comparable scopes. `statement_change` includes
changes in state, provenance of inheritance, and conditions newly stated or
no longer stated. The latter records a difference in retained evidence. The
underlying commercial restriction can remain unresolved. `scope_change`
records differences in extracted scope, including when the same clause
appears under a different heading or moves to the campaign root.
`non_semantic_change` records a different representative response with
equivalent extracted eligibility. Clause edits and duplicate counts remain
available in the change details. `uncertainty` marks evidence gaps,
ambiguous correspondence or unresolved interpretation. A record can also
be tagged `reversion` while retaining its other categories.

Scope matching starts with unique historical keys and exact labels under
matched parents. Repeated, moved or renamed sections need corroborating,
uniquely shared clauses. Generic waiting or audience wording alone is
insufficient to establish a rename. Where the correspondence remains
ambiguous, the report cites the scopes for review and leaves their conditions
unpaired. A partially parsed replacement remains ambiguous. Changes are
limited to conditions the eligibility extractor recognises, and a change in
markup can affect its scope interpretation.

The JSON includes the whole-archive and selected-record summaries,
observation and response references, stable event and delta IDs, field
differences, clause occurrences, and evidence keys. IDs are independent of
unrelated observations appended to the archive. Use an evidence key with
`just explain-eligibility --archive PATH KEY` to inspect the retained terms.

The eligibility insights report separates exact, locally stated starts
from possible earlier or tied candidates based on inference, month precision
or parent campaign context. It lists contradictory ranges as excluded
evidence and retains their original citations.
