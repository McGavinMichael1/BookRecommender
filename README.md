# BookRecommender

A content-based book recommendation system for SFF. Instead of popularity signals
("people who bought X also bought Y"), it recommends from actual book content:
structured metadata (Open Library, ISFDB) plus LLM-synthesized thematic profiles,
embedded and searched by similarity.

See [PROJECT_PLAN.md](PROJECT_PLAN.md) for the full phased plan and design rationale.

## Project structure

```
BookRecommender/
├── PROJECT_PLAN.md          # phased plan + design rationale
├── README.md
├── pyproject.toml           # project metadata + dependencies (managed by uv)
├── .python-version          # pins Python 3.12 (uv installs it if missing)
├── uv.lock                  # locked dependency versions, committed
├── bookrec/                 # the package — reusable logic, one module per phase
│   └── __init__.py
├── scripts/                 # thin runnable entry points, added per phase
├── data/                    # gitignored contents
│   ├── raw/                 # untouched API responses (Open Library, ISFDB)
│   ├── processed/           # normalized schema output
│   └── profiles/            # cached LLM thematic profiles
└── tests/
```

Conventions:

- **Modules are created when their phase starts** — no empty placeholders.
- **Dependencies are added per phase** with `uv add`, starting from just `httpx`.
- **`data/raw/` is never modified** — it holds exactly what the APIs returned, so
  the pipeline can re-normalize without re-fetching.

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```
uv sync
```

That installs the pinned Python and all locked dependencies into `.venv`.
