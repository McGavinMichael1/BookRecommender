"""Measure how much of the pool has descriptive text, and from where.

The ISBN probe found only 21.8% of the pool reaching an Open Library *work*
description. Two further sources were never measured: Open Library *edition*
descriptions, and ISFDB's own ``title_synopsis``. Until they are, it is not
knowable whether the semantic signal collapsed or simply isn't where the design
assumed it was.

    uv run python -m scripts.probe_blurb_coverage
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
    args = parser.parse_args(argv)

    isfdb = args.raw / "isfdb.backup.zip"
    editions = args.raw / "ol_dump_editions_latest.txt.gz"
    works = args.raw / "ol_dump_works_latest.txt.gz"

    for path in (isfdb, editions, works):
        if not path.exists():
            print(f"missing dump: {path}", file=sys.stderr)
            return 1

    started = time.monotonic()

    print("Pass 1/3 — ISFDB titles, pubs, pub_content, notes", file=sys.stderr)
    pool = audit.collect_isfdb_isbns(isfdb, progress=True)
    print(
        f"  pool {len(pool.pool_titles):,} novels, "
        f"{len(pool.synopsis_lengths):,} with an ISFDB synopsis, "
        f"{len(pool.edition_counts):,} with at least one publication  "
        f"[{_elapsed(started)}]",
        file=sys.stderr,
    )

    print("Pass 2/3 — Open Library editions", file=sys.stderr)
    matches = audit.match_openlibrary_editions(editions, pool.isbn_to_title, progress=True)
    edition_titles = {title for title, length in matches.description_lengths.items() if length}
    print(
        f"  {len(matches.works_by_title):,} novels matched, "
        f"{len(edition_titles):,} of them via an edition carrying a description  "
        f"[{_elapsed(started)}]",
        file=sys.stderr,
    )

    wanted = {key for keys in matches.works_by_title.values() for key in keys}
    print(f"Pass 3/3 — Open Library works ({len(wanted):,} keys)", file=sys.stderr)
    work_lengths = audit.collect_work_descriptions(works, wanted, progress=True)
    work_titles = {
        title for title, keys in matches.works_by_title.items() if keys & set(work_lengths)
    }
    print(
        f"  {len(work_lengths):,} works carry a description, covering "
        f"{len(work_titles):,} novels  [{_elapsed(started)}]",
        file=sys.stderr,
    )

    # Every pool title has an edition count, including the ones with no
    # publications at all — they belong in the bottom decile, not nowhere.
    edition_counts = {title: pool.edition_counts.get(title, 0) for title in pool.pool_titles}

    summary = audit.summarize_blurbs(
        pool_titles=pool.pool_titles,
        isfdb_titles=set(pool.synopsis_lengths),
        ol_work_titles=work_titles,
        ol_edition_titles=edition_titles,
        buckets=audit.assign_buckets(edition_counts),
        lengths={
            "isfdb_synopsis": list(pool.synopsis_lengths.values()),
            "open_library_work": list(work_lengths.values()),
            "open_library_edition": [
                length for length in matches.description_lengths.values() if length
            ],
        },
        samples=pool.synopsis_samples,
    )
    summary["matched_titles"] = len(matches.works_by_title)
    summary["edition_count_percentiles"] = audit.percentiles(list(edition_counts.values()))

    json_path, markdown_path = audit.write_report(
        summary, args.out, name="blurb_coverage", render=audit.render_blurb_report
    )
    print(f"\nWrote {json_path} and {markdown_path}  [{_elapsed(started)}]", file=sys.stderr)
    print(audit.render_blurb_report(summary))
    return 0


def _elapsed(started: float) -> str:
    seconds = int(time.monotonic() - started)
    return f"{seconds // 60}m{seconds % 60:02d}s"


if __name__ == "__main__":
    raise SystemExit(main())
