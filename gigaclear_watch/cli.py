"""Command line interface for Gigaclear Watch."""

import argparse
import sqlite3
import time
from pathlib import Path

import httpx

from .collector import collect, fetch
from .reporting import summary


def main():
    parser = argparse.ArgumentParser(
        description="Archive Gigaclear residential terms and export a catalogue."
    )
    parser.add_argument("--data", type=Path, default=Path("data"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--twice-daily", action="store_true", help="Repeat every 12 hours"
    )
    mode.add_argument(
        "--summary", action="store_true", help="Show latest collection counts"
    )
    args = parser.parse_args()
    if args.summary:
        summary(args.data)
        return 0

    args.data.mkdir(parents=True, exist_ok=True)
    with (
        sqlite3.connect(args.data / "archive.sqlite3") as db,
        httpx.Client(
            timeout=30,
            headers={"User-Agent": "GigaclearWatch/0.1 (personal terms archive)"},
        ) as client,
    ):
        while True:
            result = collect(db, args.data, lambda url: fetch(client, url))
            if not args.twice_daily:
                return result
            time.sleep(12 * 3600)


if __name__ == "__main__":
    raise SystemExit(main())
