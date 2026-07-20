# Metadata Ingestion & Data Audit — Design

Date: 2026-07-20
Covers: Phase 0 (scoping & data audit) and Phase 1 (ingestion pipeline)

## Problem

BookRecommender recommends SFF books by content rather than popularity. Before any
embedding or similarity work can be designed sensibly, two things must exist:

1. A local database of SFF novels with the metadata that carries semantic signal.
2. Evidence about what that metadata actually contains — how much of it is populated,
   and crucially, whether coverage differs between famous books and midlist ones.

Without (2), the embedding design rests on guesses. This spec produces both.

## Decisions and rationale

### The corpus is derived, not curated

The original plan called for a hand-picked seed of 200–500 books. That is rejected:
a hand-picked list is biased toward books the curator already likes, which
contaminates a project whose entire premise is escaping recommendation bias. It is
also slow, and this is a side project built around full-time work and part-time study.

The corpus is instead derived from the ISFDB database dump, which holds roughly
265,000 novel titles out of ~2.47M titles of all types.

### Metadata first; LLM thematic profiles deferred

The original Phase 2 generated LLM thematic profiles per book. That is deferred to
Phase 6 for two reasons: it costs money per book, and it would be adopted without
evidence that it beats a cheaper approach. v1 uses structured metadata plus publisher
blurb text — free to run, and it establishes the baseline that LLM profiles must
later beat to justify their cost.

### Two layers, not one corpus

Metadata ingestion is cheap and one-time. Profiling and embedding are expensive and
incremental. Conflating them forces a premature "which 300 books?" decision.

So: the **candidate pool** is every English SFF novel in the dump. Any book outside
the pool can never be recommended — that is a hard recall ceiling, and no sampling
scheme fixes it. Keeping the pool complete removes the ceiling entirely. Narrower
selection happens later, as a query, not as a filter at load time.

### Notability is a band, not a threshold

The goal is not obscure books; it is books that are not on every Reddit thread.
That is a band in the middle of the distribution. **Edition count** expresses it
without touching Goodreads or Reddit: a novel reprinted fourteen times across thirty
years is established but says nothing about current hype, while a novel with a single
1978 printing is the thin-data obscurity to avoid.

Note the tension honestly: edition count is a popularity-shaped signal. Using it for
corpus selection does not violate "no popularity signal enters the embedding" — it
never becomes a feature — but it is recorded here rather than left to sneak in
unexamined.

Band thresholds are **not** guessed. They are chosen from the real edition-count
distribution reported by the audit.

### Offline bulk ETL, not crawling

Open Library explicitly asks bulk users to use its monthly data dumps rather than the
API. Combined with the ISFDB dump, the entire pipeline becomes one offline ETL job:
no rate limits, no API keys, reproducible, and the dump parser earns its keep twice
instead of being ISFDB-only throwaway work.

### Licensing shapes storage

- ISFDB: CC BY 4.0 — commercial use permitted with attribution.
- Open Library metadata: CC0 — public domain.
- Publisher blurb text: third-party copyrighted regardless of the above.

Therefore blurb text lives in a **separate, gitignored database file**. Embeddings
derive from it; it is never redisplayed. The "why similar" explanation is generated
from shared tags and themes, not quoted marketing copy. This costs nothing now and
avoids a provenance cleanup later. Google Books is dropped as a source — its terms
are meaningfully more restrictive than either source above.

This is a design precaution, not legal advice.

## Architecture

```
ISFDB MySQL dump  ─┐
                   ├─→ parsers ─→ SQLite (books.db) ─→ audit report (markdown)
Open Library dump ─┘        └─→ descriptions.db (gitignored, blurb text)
```

The sources join on **ISBN**: ISFDB publication records carry ISBNs, Open Library
editions carry ISBNs. This is the riskiest assumption in the design. The match rate
is a required audit output, not something discovered later.

## Components

| Module | Responsibility |
|---|---|
| `bookrec/dumps.py` | Locate/verify dumps, record source and date for attribution |
| `bookrec/mysqldump.py` | Stream a mysqldump, yield rows for selected tables. Knows nothing about books. |
| `bookrec/openlibrary.py` | Stream Open Library gzipped TSV+JSON dumps |
| `bookrec/schema.py` | SQLite DDL and connection setup, behind a thin storage interface |
| `bookrec/load.py` | Orchestrate parse → normalize → insert. Idempotent, resumable. |
| `bookrec/audit.py` | Compute coverage statistics, emit the report |
| `scripts/*.py` | Thin entry points, no logic |

`mysqldump.py` is deliberately generic. It is a dump parser, not an ISFDB parser —
which is what makes it unit-testable against small handwritten fixtures rather than a
multi-gigabyte file.

**Ownership:** `schema.py` and `load.py` are written by hand, not by Claude. The schema
and the normalization/dedup rules are the design decisions this phase exists to make,
and every later phase is built on them. Claude writes the parsers (`mysqldump.py`,
`openlibrary.py`, `dumps.py`) and the audit report — unfamiliar formats and reporting
boilerplate. See the division-of-labour note in PROJECT_PLAN.md.

Storage sits behind a thin interface so that a later move to Postgres + pgvector is a
swap rather than a rewrite. SQLite is the v1 choice: it is genuinely strong for
read-heavy single-node work and deploys as a file.

## Schema

- `books` — canonical ISFDB title id (PK), title, year, language, type, series, series position
- `book_aliases` — variant and alternate titles, searchable
- `authors`, `book_authors`
- `tags`, `book_tags` — ISFDB user-contributed tags
- `awards`, `book_awards` — award name, category, year, won vs. nominated
- `publishers`
- `editions` — one row per publication: publisher, year, ISBN, format. The notability signal.
- `descriptions` — *separate gitignored DB*: book id, source, matched ISBN, blurb text

### Dedup

**Variant titles collapse to their canonical parent.** ISFDB stores retitles,
pseudonymous editions, and translations as separate title records pointing at a
parent. Without collapsing them, one novel appears several times with its edition
count split across the copies — which would corrupt the notability signal that
everything else depends on. Alternate titles are preserved in `book_aliases`.

Reprints become `editions` rows, never new `books` rows. The invariant is asserted in
tests: one row in `books` per distinct work.

`descriptions` is deliberately one-to-many. When several Open Library works match one
ISFDB title, all matched blurbs are stored rather than resolved; the audit reports how
often this happens so the resolution rule can be chosen from evidence.

## Error handling

Messy data is the normal case. Missing fields become `NULL`, never a crash. Unmatched
ISBNs are logged with counts, never silently dropped. Loads are idempotent and
resumable — a crash forty minutes in must not mean starting over.

Parser correctness is verified by asserting parsed row counts against the dump's own
totals, plus golden-record checks against well-known books. That combination is what
catches MySQL string-escaping bugs, which is where a hand-rolled parser fails if it
fails at all.

ISFDB returns HTTP 403 to automated fetches, so its dump is downloaded manually once.
Tooling must say so explicitly rather than fail cryptically.

## Testing

TDD on the parsers, against small handwritten dump fixtures covering escaped quotes
and backslashes, embedded newlines, `NULL` versus the literal string `'NULL'`,
multi-row `INSERT` statements, and column names parsed from `CREATE TABLE`.

An integration test runs the full pipeline over a truncated dump and asserts the book
count, the one-row-per-work invariant, and that aliases attach to canonical parents.

## Definition of done

A populated SQLite database of all English SFF novels joined to authors, tags, awards,
publishers, and editions — with blurbs where matchable — plus a written audit report
containing:

- Row counts per table, validated against the dump's own totals
- The ISFDB ↔ Open Library ISBN match rate
- Tag and blurb coverage **broken down by notability band** (edition-count decile)
- The edition-count distribution, so band thresholds come from data
- How many books matched multiple Open Library descriptions

## Risks

1. **ISBN match rate unknown.** If low, blurb coverage collapses and the main semantic
   signal with it. Measured in the audit; if poor, the next spec changes direction.
2. **Tag coverage likely skews toward well-known books.** This cuts directly against
   the midlist goal. Reporting coverage by band surfaces it in week one rather than at
   evaluation time.
3. **ISFDB table and column names are assumed, not confirmed.** The real schema is
   verified against the downloaded dump before the loader is hardened against it.

## Non-goals

No UI. No collaborative filtering. No cross-genre support. No full-text ingestion. No
LLM calls in v1.
