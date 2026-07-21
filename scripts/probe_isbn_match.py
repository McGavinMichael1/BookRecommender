"""Measure the ISFDB ↔ Open Library ISBN match rate.

Three streaming passes over the raw dumps, no SQLite involved:

    uv run python -m scripts.probe_isbn_match

Add ``--skip-works`` to stop after the match rate and skip blurb coverage.
"""

import argparse
import sys
import time
from pathlib import Path

from bookrec import audit

RAW = Path("data/raw")
REPORTS = Path("data/reports")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--out", type=Path, default=REPORTS)
    parser.add_argument("--skip-works", action="store_true")
    args = parser.parse_args(argv)

    isfdb = args.raw / "isfdb.backup.zip"
    editions = args.raw / "ol_dump_editions_latest.txt.gz"
    works = args.raw / "ol_dump_works_latest.txt.gz"

    for path in (isfdb, editions) + ((works,) if not args.skip_works else ()):
        if not path.exists():
            print(f"missing dump: {path}", file=sys.stderr)
            return 1

    started = time.monotonic()

    print("Pass 1/3 — ISFDB titles, pubs, pub_content", file=sys.stderr)
    pool = audit.collect_isfdb_isbns(isfdb, progress=True)
    print(
        f"  pool {len(pool.pool_titles):,} novels, "
        f"{len(pool.isbn_to_title):,} English ISBNs "
        f"({len(pool.isbn_to_title_any_language):,} incl. translations), "
        f"{pool.isbn_collisions:,} collisions  [{_elapsed(started)}]",
        file=sys.stderr,
    )

    print("Pass 2/3 — Open Library editions", file=sys.stderr)
    matches = audit.match_openlibrary_editions(editions, pool.isbn_to_title, progress=True)
    print(
        f"  {matches.matched_editions:,} matched editions over "
        f"{matches.scanned_editions:,} scanned, "
        f"{len(matches.works_by_title):,} novels matched  [{_elapsed(started)}]",
        file=sys.stderr,
    )

    described_titles = 0
    if not args.skip_works:
        wanted = {key for keys in matches.works_by_title.values() for key in keys}
        print(f"Pass 3/3 — Open Library works ({len(wanted):,} keys)", file=sys.stderr)
        described = audit.collect_described_works(works, wanted, progress=True)
        described_titles = sum(
            1 for keys in matches.works_by_title.values() if keys & described
        )
        print(
            f"  {len(described):,} works carry a description, covering "
            f"{described_titles:,} novels  [{_elapsed(started)}]",
            file=sys.stderr,
        )

    summary = audit.summarize(
        pool_titles=len(pool.pool_titles),
        titles_with_isbn=len(pool.titles_with_isbn),
        matched_titles=len(matches.works_by_title),
        described_titles=described_titles,
        matched_editions=matches.matched_editions,
        matched_editions_without_work=matches.matched_editions_without_work,
        works_per_title={title: len(keys) for title, keys in matches.works_by_title.items()},
    )
    summary["isbn_collisions"] = pool.isbn_collisions
    summary["novel_records"] = pool.novel_records
    summary["variant_records"] = pool.variant_records
    summary["scanned_editions"] = matches.scanned_editions
    summary["skipped_works_pass"] = args.skip_works

    json_path, markdown_path = audit.write_report(summary, args.out)
    print(f"\nWrote {json_path} and {markdown_path}  [{_elapsed(started)}]", file=sys.stderr)
    print(audit.render_report(summary))
    return 0


def _elapsed(started: float) -> str:
    seconds = int(time.monotonic() - started)
    return f"{seconds // 60}m{seconds % 60:02d}s"


if __name__ == "__main__":
    raise SystemExit(main())
