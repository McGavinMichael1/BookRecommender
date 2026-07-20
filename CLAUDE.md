# BookRecommender

Content-based SFF book recommender. Recommends from book content (metadata + LLM-synthesized
thematic profiles, embedded and searched by similarity), never from popularity signals.

See [PROJECT_PLAN.md](PROJECT_PLAN.md) for phases, design rationale, and the Phase 0 data audit.

## Commands

Managed by [uv](https://docs.astral.sh/uv/) — never use bare `pip` or `python`.

```bash
uv sync                        # install pinned Python 3.12 + locked deps into .venv
uv add <pkg>                   # add a dependency (updates pyproject.toml + uv.lock)
uv run pytest                  # run tests
uv run python scripts/<x>.py   # run an entry point
```

## Layout

- `bookrec/` — reusable logic, one module per phase
- `scripts/` — thin runnable entry points
- `tests/`
- `data/raw/` — untouched API responses; `data/processed/` — normalized; `data/profiles/` — cached LLM profiles

Contents of `data/` are gitignored (only `.gitkeep` is tracked) — never commit fetched data.

**Modules are created when their phase starts.** No empty placeholder files. Empty dirs and an
empty `bookrec/__init__.py` are expected pre-Phase-1, not something to fill in.

## Hard constraints

- **No popularity signal may enter an embedded field.** Open Library leaks it in two places:
  `subject` carries bestseller tags (`"New York Times bestseller"`, `nyt:mass-market-monthly=…`)
  and `description` prose names awards (Dune's names its Hugo/Nebula wins). Filter both before
  embedding, or the popularity-agnostic guarantee breaks silently. Flag any new field added to
  the embedding text for this.
- **`data/raw/` is append-only.** It holds exactly what the APIs returned so the pipeline can
  re-normalize without re-fetching. Never rewrite or clean in place.
- **Open Library returns duplicate Work records for the same book**, and omnibus records are
  often richer than the solo ones (*Shadow of the Torturer* vs *Shadow & Claw*). Canonicalization
  is an open question — don't assume one record per book.
- **ISFDB has no JSON API** — DB dump or scraping. Its structured fields (series, awards) are
  reliable; its folksonomy tags are not, especially for recent titles.
- Filter to English-language originals — translations appear as separate records.

## Working agreement

PROJECT_PLAN.md assigns Claude a specific role per phase; the rest is deliberately the user's
to write. **Before writing code, check that phase's "Claude's role" line. If the task falls
outside it, explain the approach and ask rather than implementing.**

Roughly: Claude helps with Open Library request/pagination and ISFDB dump parsing (Phase 1),
prompt/JSON-schema design and hallucination checking (Phase 2), sentence-transformers setup
(Phase 3), and eval methodology (Phase 5). Schema design, normalization logic, and the core
query logic (Phase 4) are the user's.
