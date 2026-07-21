"""Measurement over the raw dumps — no schema, no loader, no SQLite.

The design calls the ISFDB↔Open Library ISBN join "the riskiest assumption in
the design". This module measures it, because a poor result invalidates schema
work done first while a good result costs an afternoon to obtain.

Nothing here writes to ``data/raw/`` or normalizes anything for storage. The
ISBN canonicalization below is a *measurement* device: it exists so that both
sides are compared in one space, not because ISBNs are stored this way. That
decision belongs to the loader.
"""

import io
import json
import sys
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from bookrec import mysqldump, openlibrary

NOVEL = "NOVEL"
ENGLISH = "English"

# title_parent is int(11) NOT NULL DEFAULT '0' — a canonical title carries 0,
# not NULL. `WHERE title_parent IS NULL` returns nothing, which reads as "no
# data" rather than "wrong predicate".
NO_PARENT = "0"


# --- ISBN canonicalization -------------------------------------------------


def canonical_isbn13(raw: str | None) -> str | None:
    """Reduce an ISBN in any form to 13 digits, or ``None`` if it isn't one.

    ISFDB's ``pub_isbn`` is ``varchar(100)`` free text and largely ISBN-10 for
    older printings; Open Library splits ``isbn_10`` and ``isbn_13`` into
    separate fields. Raw string comparison across those two would understate
    the match rate badly.

    The incoming check digit is deliberately *not* validated. A typo in ISFDB
    should show up as a book Open Library happens not to match, not as a book
    this probe refused to look for.
    """
    if not raw:
        return None

    digits = "".join(char for char in raw if char.isalnum()).upper()

    if len(digits) == 13 and digits.isdigit():
        return digits

    if len(digits) == 10 and digits[:9].isdigit() and (digits[9].isdigit() or digits[9] == "X"):
        body = "978" + digits[:9]
        return body + _check_digit_13(body)

    return None


def _check_digit_13(body: str) -> str:
    """The ISBN-13 check digit for the first twelve digits.

    Recomputed, never carried over from the ISBN-10 — the two use different
    algorithms, and reusing the old digit produces a plausible-looking number
    that matches nothing.
    """
    total = sum(int(digit) * (3 if index % 2 else 1) for index, digit in enumerate(body))
    return str(-total % 10)


# --- ISFDB side ------------------------------------------------------------


@dataclass
class IsfdbPool:
    """What one pass over the ISFDB dump yields for the probe."""

    pool_titles: set[int] = field(default_factory=set)
    """English canonical NOVEL title ids — the candidate pool, ISBN or not."""

    isbn_to_title: dict[str, int] = field(default_factory=dict)
    """ISBN-13 → canonical title id, from English-language title records only."""

    isbn_to_title_any_language: dict[str, int] = field(default_factory=dict)
    """The same, including translated variants, so the gap can be reported."""

    titles_with_isbn: set[int] = field(default_factory=set)
    """Pool titles reachable by at least one English-language ISBN."""

    edition_counts: dict[int, int] = field(default_factory=dict)
    """Pool title → publications, variants folded in. The notability signal.

    Translations count. A novel published in twelve languages has been
    published twelve more times, which is what the count is measuring — but it
    is a choice, and the alternative (English printings only) is defensible.
    """

    synopsis_lengths: dict[int, int] = field(default_factory=dict)
    """Pool title → length of its ISFDB synopsis text, where it has one."""

    synopsis_samples: list[str] = field(default_factory=list)
    """A few real synopses, for judging cataloguer-summary vs lifted blurb."""

    novel_records: int = 0
    variant_records: int = 0
    isbn_collisions: int = 0
    """ISBNs claimed by more than one canonical title — a real-world ambiguity."""


@contextmanager
def open_isfdb(path: Path | str) -> Iterator[TextIO]:
    """Open the dump's single entry as text.

    The archive holds exactly one entry whose name is a Windows-cygwin path
    with no extension, so it cannot be found by suffix — take the first entry
    rather than guessing a name. ``mysqldump.parse_dump`` takes text and
    ``zipfile.open`` gives bytes, hence the wrapper.
    """
    with zipfile.ZipFile(path) as archive:
        with archive.open(archive.infolist()[0].filename) as raw:
            yield io.TextIOWrapper(raw, encoding="utf-8", errors="replace")


def collect_isfdb_isbns(
    path: Path | str, progress: bool = False, samples: int = 12
) -> IsfdbPool:
    """Build the ISBN → canonical-title map for English SFF novels.

    Two passes over the archive rather than one. ``notes`` and ``pub_content``
    both sort before ``titles``, so a single pass would have to hold every note
    and content row in memory before it knew which ones mattered — and `notes`
    is 1.35M rows of ``mediumtext``. Decompressing 1.6GB twice is cheaper than
    that, and does not depend on the dump's table ordering staying put.
    """
    pool = IsfdbPool()

    # Pass one: languages, titles, publications.
    english: set[str] = set()
    parents: dict[int, int] = {}
    languages: dict[int, str] = {}
    pub_isbns: dict[int, str] = {}
    synopsis_notes: dict[int, int] = {}  # title record → note id

    with open_isfdb(path) as handle:
        rows = mysqldump.parse_dump(handle, {"languages", "titles", "pubs"})
        for table, row in _with_progress(rows, progress, "isfdb pass 1"):
            if table == "languages":
                if row["lang_name"] == ENGLISH:
                    english.add(row["lang_id"])

            elif table == "titles":
                if row["title_ttype"] != NOVEL:
                    continue
                title_id = int(row["title_id"])
                parent = row["title_parent"] or NO_PARENT
                pool.novel_records += 1
                if parent != NO_PARENT:
                    pool.variant_records += 1
                    parents[title_id] = int(parent)
                languages[title_id] = row["title_language"]

                # title_synopsis is int(11), an FK into `notes` — read as a
                # string it yields a row of digits that looks like a very
                # short synopsis.
                if note_id := row.get("title_synopsis"):
                    synopsis_notes[title_id] = int(note_id)

            elif table == "pubs":
                if isbn := canonical_isbn13(row["pub_isbn"]):
                    pub_isbns[int(row["pub_id"])] = isbn

    # A canonical English NOVEL is one with no parent whose language is English.
    pool.pool_titles = {
        title_id
        for title_id, language in languages.items()
        if title_id not in parents and language in english
    }

    # Only English-language title records contribute a synopsis, for the same
    # reason translated ISBNs are held apart: a German variant's synopsis is
    # German text.
    wanted_notes: dict[int, int] = {}
    for record_id, note_id in synopsis_notes.items():
        if languages.get(record_id) not in english:
            continue
        canonical = parents.get(record_id, record_id)
        if canonical in pool.pool_titles:
            wanted_notes[note_id] = canonical

    # Pass two: the titles↔pubs join and the synopsis text, now that both ends
    # of each are known.
    with open_isfdb(path) as handle:
        rows = mysqldump.parse_dump(handle, {"pub_content", "notes"})
        for table, row in _with_progress(rows, progress, "isfdb pass 2"):
            if table == "notes":
                canonical = wanted_notes.get(int(row["note_id"]))
                if canonical is None:
                    continue
                text = (row["note_note"] or "").strip()
                if not text:
                    continue
                # A canonical title and an English variant may each carry one;
                # keep the fuller text rather than whichever arrived first.
                if len(text) > pool.synopsis_lengths.get(canonical, 0):
                    pool.synopsis_lengths[canonical] = len(text)
                if len(pool.synopsis_samples) < samples:
                    pool.synopsis_samples.append(text)
                continue

            pub_id = row["pub_id"]
            title_id = row["title_id"]
            if pub_id is None or title_id is None:
                continue

            record_id = int(title_id)
            if record_id not in languages:
                continue  # not a NOVEL record

            # Variants collapse to their parent, or one novel's evidence is
            # split across records — the same failure that corrupts the
            # edition-count notability signal.
            canonical = parents.get(record_id, record_id)
            if canonical not in pool.pool_titles:
                continue

            pool.edition_counts[canonical] = pool.edition_counts.get(canonical, 0) + 1

            isbn = pub_isbns.get(int(pub_id))
            if isbn is None:
                continue

            existing = pool.isbn_to_title_any_language.get(isbn)
            if existing is not None and existing != canonical:
                pool.isbn_collisions += 1
            pool.isbn_to_title_any_language[isbn] = canonical

            # Translated variants would match Open Library records carrying a
            # translated blurb, which is not the text this project wants.
            if languages[record_id] in english:
                pool.isbn_to_title[isbn] = canonical
                pool.titles_with_isbn.add(canonical)

    return pool


# --- Open Library side -----------------------------------------------------


@dataclass
class EditionMatches:
    works_by_title: dict[int, set[str]] = field(default_factory=dict)
    matched_editions: int = 0
    matched_editions_without_work: int = 0
    scanned_editions: int = 0

    description_lengths: dict[int, int] = field(default_factory=dict)
    """Pool title → longest description found on any matched *edition* record.

    Editions carry blurbs as well as works, and the design assumed they did
    not. Captured during the matching pass because the 12.5GB file is already
    streaming; a separate pass would double the probe's runtime for data
    sitting in the record already being read.
    """


def match_openlibrary_editions(
    path: Path | str, isbn_to_title: dict[str, int], progress: bool = False
) -> EditionMatches:
    """Stream the editions dump, matching ISBNs against the ISFDB pool.

    12.5GB compressed, and nothing here accumulates beyond the matches
    themselves.
    """
    matches = EditionMatches()

    with openlibrary.open_dump(path) as handle:
        records = openlibrary.parse_dump(handle, {"/type/edition"})
        for record in _with_progress(records, progress, "open library editions"):
            matches.scanned_editions += 1

            titles = {
                title
                for field_name in ("isbn_10", "isbn_13")
                for value in _as_list(record.data.get(field_name))
                if (isbn := canonical_isbn13(value)) is not None
                and (title := isbn_to_title.get(isbn)) is not None
            }
            if not titles:
                continue

            matches.matched_editions += 1
            works = {
                key
                for entry in _as_list(record.data.get("works"))
                if isinstance(entry, dict) and isinstance(key := entry.get("key"), str)
            }
            if not works:
                matches.matched_editions_without_work += 1

            text = openlibrary.text_value(record.data.get("description"))
            length = len(text.strip()) if text else 0

            for title in titles:
                matches.works_by_title.setdefault(title, set()).update(works)
                if length > matches.description_lengths.get(title, 0):
                    matches.description_lengths[title] = length

    return matches


def collect_work_descriptions(
    path: Path | str, wanted: set[str], progress: bool = False
) -> dict[str, int]:
    """Work key → description length, for those of *wanted* that carry one.

    This is what turns a match rate into a blurb coverage figure. A book
    matched to an Open Library work with no description contributes nothing to
    the semantic signal, so the match alone would overstate the result. Length
    is kept because a one-line summary and a 200-word blurb are not equivalent
    signal for embedding.
    """
    lengths: dict[str, int] = {}

    with openlibrary.open_dump(path) as handle:
        records = openlibrary.parse_dump(handle, {"/type/work"})
        for record in _with_progress(records, progress, "open library works"):
            if record.key not in wanted:
                continue
            text = openlibrary.text_value(record.data.get("description"))
            if text and (stripped := text.strip()):
                lengths[record.key] = len(stripped)

    return lengths


def collect_described_works(
    path: Path | str, wanted: set[str], progress: bool = False
) -> set[str]:
    """Which of *wanted* work keys carry description text."""
    return set(collect_work_descriptions(path, wanted, progress))


def _as_list(value: object) -> list:
    if isinstance(value, list):
        return value
    if value is None:
        return []
    return [value]


# --- Notability buckets ----------------------------------------------------

# Bucketed by edition count itself, not by rank. Rank deciles were tried first
# and failed on this distribution: deciles 0–6 all spanned counts 0–3, so ties
# were broken by title_id and the resulting per-decile rates zigzagged with
# cataloguing order rather than with notability. Unequal bucket sizes are the
# honest trade — a bucket that says "exactly 2 editions" means something,
# where "the fourth tenth" did not.
BUCKETS: tuple[tuple[str, int, int], ...] = (
    ("0", 0, 0),
    ("1", 1, 1),
    ("2", 2, 2),
    ("3", 3, 3),
    ("4-6", 4, 6),
    ("7-14", 7, 14),
    ("15+", 15, 2**31),
)

BUCKET_ORDER: tuple[str, ...] = tuple(label for label, _, _ in BUCKETS)


def assign_buckets(edition_counts: dict[int, int]) -> dict[int, str]:
    """Title → notability bucket label, keyed on edition count directly."""
    lookup = []
    for title, count in edition_counts.items():
        for label, low, high in BUCKETS:
            if low <= count <= high:
                lookup.append((title, label))
                break
    return dict(lookup)


# --- Report ----------------------------------------------------------------


def summarize_blurbs(
    *,
    pool_titles: set[int],
    isfdb_titles: set[int],
    ol_work_titles: set[int],
    ol_edition_titles: set[int],
    buckets: dict[int, str],
    lengths: dict[str, list[int]],
    samples: list[str],
) -> dict:
    """Per-source, union, and per-bucket blurb coverage.

    The union is what decides whether "metadata + blurb" survives as the v1
    design. The per-bucket breakdown is what decides whether it survives *for
    the books this project exists to find* — coverage concentrated in the
    heavily-reprinted buckets would mean the blurbs describe exactly the
    over-recommended titles the recommender is meant to look past.
    """
    open_library = ol_work_titles | ol_edition_titles
    covered = isfdb_titles | open_library

    by_bucket: dict[str, dict] = {}
    for label in BUCKET_ORDER:
        in_bucket = {title for title, value in buckets.items() if value == label}
        if not in_bucket:
            continue
        covered_here = len(in_bucket & covered)
        by_bucket[label] = {
            "titles": len(in_bucket),
            "covered": covered_here,
            "rate": _rate(covered_here, len(in_bucket)),
            "isfdb": len(in_bucket & isfdb_titles),
            "open_library": len(in_bucket & open_library),
        }

    return {
        "pool_titles": len(pool_titles),
        "covered": len(covered),
        "union_coverage": _rate(len(covered), len(pool_titles)),
        "isfdb_synopsis": len(isfdb_titles),
        "isfdb_coverage": _rate(len(isfdb_titles), len(pool_titles)),
        "open_library_work": len(ol_work_titles),
        "open_library_edition": len(ol_edition_titles),
        "open_library_any": len(open_library),
        "open_library_coverage": _rate(len(open_library), len(pool_titles)),
        "isfdb_only": len(isfdb_titles - open_library),
        "open_library_only": len(open_library - isfdb_titles),
        "both_sources": len(isfdb_titles & open_library),
        "uncovered": len(pool_titles - covered),
        "coverage_by_bucket": by_bucket,
        "length_percentiles": {
            source: percentiles(values) for source, values in sorted(lengths.items())
        },
        "isfdb_synopsis_samples": samples,
    }


def percentiles(values: list[int]) -> dict[str, int]:
    if not values:
        return {}
    ordered = sorted(values)
    return {
        label: ordered[min(int(len(ordered) * fraction), len(ordered) - 1)]
        for label, fraction in (("p10", 0.10), ("p50", 0.50), ("p90", 0.90))
    }


def summarize(
    *,
    pool_titles: int,
    titles_with_isbn: int,
    matched_titles: int,
    described_titles: int,
    matched_editions: int,
    matched_editions_without_work: int,
    works_per_title: dict[int, int],
) -> dict:
    """Two match rates, against two deliberately different denominators.

    Against the whole pool, the figure includes novels ISFDB holds no ISBN for
    — a ceiling no amount of Open Library coverage can lift. Against
    ISBN-bearing novels, it says whether the join itself works. Reading one as
    the other is the way to misjudge the gate.
    """
    counts = Counter(works_per_title.values())
    return {
        "pool_titles": pool_titles,
        "titles_with_isbn": titles_with_isbn,
        "matched_titles": matched_titles,
        "described_titles": described_titles,
        "matched_editions": matched_editions,
        "matched_editions_without_work": matched_editions_without_work,
        "match_rate_of_pool": _rate(matched_titles, pool_titles),
        "match_rate_of_isbn_bearing": _rate(matched_titles, titles_with_isbn),
        "blurb_coverage_of_pool": _rate(described_titles, pool_titles),
        "blurb_coverage_of_matched": _rate(described_titles, matched_titles),
        "isbn_coverage_of_pool": _rate(titles_with_isbn, pool_titles),
        "works_per_title": {str(k): v for k, v in sorted(counts.items())},
        "titles_reaching_multiple_works": sum(v for k, v in counts.items() if k > 1),
    }


def _rate(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _with_progress(items: Iterable, enabled: bool, label: str, every: int = 1_000_000):
    if not enabled:
        yield from items
        return

    for count, item in enumerate(items, start=1):
        if count % every == 0:
            print(f"  {label}: {count:,}", file=sys.stderr, flush=True)
        yield item
    print(f"  {label}: done", file=sys.stderr, flush=True)


def render_report(summary: dict) -> str:
    """Markdown, for pasting into a handoff."""
    lines = [
        "# ISBN match-rate probe",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| English canonical NOVELs (the pool) | {summary['pool_titles']:,} |",
        f"| …with at least one ISBN | {summary['titles_with_isbn']:,} "
        f"({summary['isbn_coverage_of_pool']:.1%}) |",
        f"| …matched to an Open Library edition | {summary['matched_titles']:,} |",
        f"| …reaching a work with a description | {summary['described_titles']:,} |",
        "",
        f"- **Match rate of the whole pool:** {summary['match_rate_of_pool']:.1%}",
        f"- **Match rate of ISBN-bearing novels:** "
        f"{summary['match_rate_of_isbn_bearing']:.1%}",
        f"- **Blurb coverage of the whole pool:** {summary['blurb_coverage_of_pool']:.1%}",
        f"- **Blurb coverage of matched novels:** {summary['blurb_coverage_of_matched']:.1%}",
        f"- Matched editions: {summary['matched_editions']:,} "
        f"({summary['matched_editions_without_work']:,} reached no work record)",
        f"- Titles reaching more than one Open Library work: "
        f"{summary['titles_reaching_multiple_works']:,}",
        "",
        "## Open Library works reached per ISFDB title",
        "",
        "| Works | Titles |",
        "|---|---|",
    ]
    lines += [f"| {k} | {v:,} |" for k, v in summary["works_per_title"].items()]
    return "\n".join(lines) + "\n"


def render_blurb_report(summary: dict) -> str:
    """Markdown, for pasting into a handoff."""
    pool = summary["pool_titles"]
    lines = [
        "# Blurb coverage probe",
        "",
        f"Pool: {pool:,} English canonical NOVELs.",
        "",
        "| Source | Novels covered | Of pool |",
        "|---|---|---|",
        f"| ISFDB `title_synopsis` | {summary['isfdb_synopsis']:,} "
        f"| {summary['isfdb_coverage']:.1%} |",
        f"| Open Library work `description` | {summary['open_library_work']:,} | |",
        f"| Open Library edition `description` | {summary['open_library_edition']:,} | |",
        f"| Open Library, either | {summary['open_library_any']:,} "
        f"| {summary['open_library_coverage']:.1%} |",
        f"| **Union, any source** | **{summary['covered']:,}** "
        f"| **{summary['union_coverage']:.1%}** |",
        "",
        "## Overlap",
        "",
        f"- ISFDB only: {summary['isfdb_only']:,}",
        f"- Open Library only: {summary['open_library_only']:,}",
        f"- Both: {summary['both_sources']:,}",
        f"- Neither: {summary['uncovered']:,}",
        "",
        "## Coverage by edition count",
        "",
        "Bucketed on the edition count itself, so bucket sizes differ but each",
        "bucket means something. Rank deciles were tried and discarded: seven of",
        "ten spanned counts 0-3, leaving the ordering inside them driven by",
        "title_id rather than by notability.",
        "",
        "| Editions | Titles | Covered | Rate | ISFDB | Open Library |",
        "|---|---|---|---|---|---|",
    ]
    for label, row in summary["coverage_by_bucket"].items():
        lines.append(
            f"| {label} | {row['titles']:,} | {row['covered']:,} | {row['rate']:.1%} "
            f"| {row['isfdb']:,} | {row['open_library']:,} |"
        )

    lines += ["", "## Text length (characters)", "", "| Source | p10 | p50 | p90 |", "|---|---|---|---|"]
    for source, percentiles in summary["length_percentiles"].items():
        if percentiles:
            lines.append(
                f"| {source} | {percentiles['p10']:,} | {percentiles['p50']:,} "
                f"| {percentiles['p90']:,} |"
            )

    lines += ["", "## Sample ISFDB synopses", ""]
    lines += [f"> {sample}\n" for sample in summary["isfdb_synopsis_samples"]]
    return "\n".join(lines) + "\n"


def write_report(
    summary: dict, directory: Path, name: str = "isbn_match_probe", render=render_report
) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / f"{name}.json"
    markdown_path = directory / f"{name}.md"
    json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    markdown_path.write_text(render(summary), encoding="utf-8")
    return json_path, markdown_path
