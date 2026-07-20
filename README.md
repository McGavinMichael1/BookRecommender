# BookRecommender

A content-based book recommendation system for SFF. Instead of popularity signals
("people who bought X also bought Y"), it recommends from actual book content:
structured metadata (ISFDB, Open Library) plus publisher blurb text, embedded and
searched by similarity.

Both sources are ingested from **bulk dumps**, not APIs — no crawling, no rate
limits, no API keys, and the whole pipeline is reproducible offline.

See [PROJECT_PLAN.md](PROJECT_PLAN.md) for the phased plan, and
[docs/superpowers/specs/](docs/superpowers/specs/) for design rationale.

## Project structure

```
BookRecommender/
├── PROJECT_PLAN.md          # phased plan + design rationale
├── README.md
├── pyproject.toml           # project metadata + dependencies (managed by uv)
├── .python-version          # pins Python 3.12 (uv installs it if missing)
├── uv.lock                  # locked dependency versions, committed
├── docs/superpowers/specs/  # design specs, one per phase
├── bookrec/                 # the package — reusable logic, one module per phase
│   └── __init__.py
├── scripts/                 # thin runnable entry points, added per phase
├── data/                    # gitignored contents
│   ├── raw/                 # downloaded dumps, never modified
│   ├── processed/           # books.db + descriptions.db
│   └── profiles/            # cached LLM thematic profiles (Phase 6)
└── tests/
```

Conventions:

- **Modules are created when their phase starts** — no empty placeholders.
- **Dependencies are added per phase** with `uv add`, starting from just `httpx`.
- **`data/raw/` is never modified** — it holds the dumps exactly as downloaded, so
  the pipeline can re-normalize without re-downloading.
- **Blurb text lives only in `descriptions.db`**, separate from `books.db`. It is
  third-party copyrighted while the surrounding metadata is CC BY / CC0, so it is
  used to compute embeddings and never redisplayed.

## Data sources

| Source | License | Notes |
|---|---|---|
| [ISFDB](https://isfdb.org) | CC BY 4.0 | Commercial use OK with attribution. Dump must be downloaded manually — the site returns 403 to automated fetches. |
| [Open Library](https://openlibrary.org) | CC0 (metadata) | Bulk users are directed to the monthly dumps rather than the API. |

Publisher blurb text is copyrighted by its respective publishers regardless of the
above, and is handled accordingly.

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```
uv sync
```

That installs the pinned Python and all locked dependencies into `.venv`.
