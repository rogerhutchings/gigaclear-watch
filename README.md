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
