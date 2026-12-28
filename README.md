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

`just summary` reads `data/archive.sqlite3` and reports new, changed, unchanged and failed checks, including the two discovery sources. If a collection is in progress, the counts reflect the checks recorded so far in that pass. If there is no local archive or collection yet, the command reports that and exits successfully.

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

## What is preserved

The monthly index and sitemap are the two discovery sources. Only direct HTTPS residential terms child pages with simple slugs on Gigaclear are eligible. No login, postcode lookup or redirects. A newly linked page can appear between runs and vanish before the next one. Unlisted offers, PDFs, nested URLs and client-rendered text may be missed.

The versions table stores the first response body (gzip compressed) per URL and unique title/main-text combination. Discovery changes also count for the two seed pages. HTML-only changes are ignored. The checks table records each observation including reversions and failures. A bad response cannot replace the last saved version. Previously discovered pages remain in the catalogue with their last check date even after disappearing. One-shot mode exits 1 for partial collection failure. Continuous mode logs errors and retries next cycle. There are no push alerts yet.

Inspect a captured version locally from the project root with Python 3

```python
import gzip
import sqlite3
from pathlib import Path

with sqlite3.connect("file:data/archive.sqlite3?mode=ro", uri=True) as db:
    row = db.execute(
        "SELECT raw_gzip FROM versions WHERE url LIKE ? ORDER BY captured DESC LIMIT 1",
        ("%/terms-and-conditions-july-2026",),
    ).fetchone()
    if row:
        Path("july-2026.html").write_bytes(gzip.decompress(row[0]))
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
