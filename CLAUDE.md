# BookRecommender

Content-based SFF book recommender. Recommends from book content — structured metadata plus
publisher blurb text, embedded and searched by similarity — never from popularity signals.
LLM-synthesized thematic profiles are a deferred Phase 6 enhancement that must beat the free
baseline to earn their cost, **not** a v1 dependency.

Everything is offline bulk ETL over published dumps (ISFDB, Open Library). No crawling, no
API pagination, no keys.

See [PROJECT_PLAN.md](PROJECT_PLAN.md) for phases, design rationale, and the Phase 0 data
audit, and [docs/handoffs/](docs/handoffs/) for the current state of play.

## Commands

Managed by [uv](https://docs.astral.sh/uv/) — never use bare `pip` or `python`.

```bash
uv sync                                      # pinned Python 3.12 + locked deps into .venv
uv add <pkg>                                 # add a dependency (updates pyproject.toml + uv.lock)
uv run pytest                                # run tests
uv run python -m scripts.fetch_dumps --check # run an entry point
```

Entry points run as **`-m scripts.<name>` from the repo root**. `bookrec` is not installed as
a package, so `uv run python scripts/<x>.py` cannot import it.

## Layout

- `bookrec/` — reusable logic, one module per phase
- `scripts/` — thin runnable entry points, no logic
- `tests/`
- `data/raw/` — downloaded dumps exactly as published, plus `SOURCES.json` provenance;
  `data/processed/` — `books.db` + `descriptions.db`; `data/profiles/` — cached LLM profiles (Phase 6)

Contents of `data/` are gitignored (only `.gitkeep` is tracked) — never commit fetched data.

**Modules are created when their phase starts.** No empty placeholder files.

## Hard constraints

- **No popularity signal may enter an embedded field.** Open Library leaks it in two places:
  `subjects` carries bestseller tags (`"New York Times bestseller"`, `nyt:mass-market-monthly=…`)
  and `description` prose names awards (Dune's names its Hugo/Nebula wins). Filter both before
  embedding, or the popularity-agnostic guarantee breaks silently. Flag any new field added to
  the embedding text for this. Edition count is the one deliberate exception: it selects and
  ranks, and never becomes a feature.
- **Parsers extract; they do not filter or coerce.** Stripping contamination or normalizing
  types at parse time destroys what `data/raw/` exists to preserve. Filtering happens at
  embedding time, normalization in the loader.
- **`data/raw/` is append-only.** It holds exactly what was published, so the pipeline can
  re-normalize without re-downloading. Never rewrite or clean in place.
- **Blurb text lives only in `descriptions.db`**, never `books.db`, and is never redisplayed.
  It is third-party copyrighted while the surrounding metadata is CC0 / CC BY. Embeddings
  derive from it; "why similar" explanations come from tags and themes.
- **Open Library returns duplicate Work records for the same book**, and omnibus records are
  often richer than the solo ones (*Shadow of the Torturer* vs *Shadow & Claw*). Canonicalization
  is an open question — don't assume one record per book.
- **ISFDB has no JSON API and returns 403 to automated fetches.** Its dump is a manual,
  one-time download, published as a **zip**, not gzip (`data/raw/isfdb.backup.zip`) — the
  Open Library dumps are gzip, so the two need different handling. Its structured fields
  (series, awards) are
  reliable; its folksonomy tags are not, especially for recent titles.
- **Variant titles collapse to their canonical parent.** Otherwise one novel appears several
  times with its edition count split across the copies, corrupting the notability signal
  everything else depends on.
- Filter to English-language originals — translations appear as separate records.

## Data format gotchas

Verified against the real dumps, not the docs (which understate the file sizes):

- Both Open Library dumps are gzipped 5-column TSV: `type`, `key`, `revision`,
  `last_modified`, JSON payload.
- **`description` appears in two shapes in the same file** — a bare string *and*
  `{"type": "/type/text", "value": …}`. Handling only one silently drops the other.
- ISBNs are on **edition** records; descriptions are mostly on **work** records. The join is
  therefore two passes: ISBN → work key, then work key → description.

## Testing

TDD, and no network in tests — parsers are tested against small handwritten fixtures, and
HTTP against `httpx.MockTransport`. Dump parsers fail silently when they fail (plausible rows,
corrupted text), so every escaping and shape case gets its own explicit test.

## Working agreement

PROJECT_PLAN.md assigns Claude a specific role per phase; the rest is deliberately the user's
to write. **Before writing code, check that phase's "Claude's role" line. If the task falls
outside it, explain the approach and ask rather than implementing.**

The rule behind it: Claude takes work that is unfamiliar-but-mechanical (parsing formats,
wiring up libraries); the user takes the design decisions and the parts where wrestling with
the problem is the point.

Roughly: Claude writes the dump parsers and acquisition/audit tooling (Phases 0–1),
sentence-transformers setup (Phase 3), eval methodology (Phase 5), and prompt/JSON-schema
design with hallucination checking (Phase 6). **The SQLite schema, the normalization and dedup
rules (`schema.py`, `load.py`), the query logic (Phase 4), and every judgement about what the
data means are the user's.**
