# Handoff — next step is `bookrec/openlibrary.py`

Date: 2026-07-20
Follows: [the metadata ingestion design](../superpowers/specs/2026-07-20-metadata-ingestion-design.md)

## Where things stand

Merged on `main`:

- `bookrec/mysqldump.py` — streaming mysqldump parser, 17 tests. Generic: it takes a dump
  and a set of table names and yields rows. Knows nothing about books.
- `bookrec/dumps.py` + `scripts/fetch_dumps.py` — dump registry, resumable fetch, verify,
  provenance. 18 tests. Resume was verified against the live Open Library server, not just
  against mocks.

Not done, and blocking everything downstream:

- **The dumps are not downloaded.** `data/raw/` holds only `.gitkeep`.
- The Phase 0 coverage audit — the gate that decides whether metadata-first survives —
  cannot start until they are.

## Do this first, it runs unattended

```bash
uv run python -m scripts.fetch_dumps --check          # what's missing
uv run python -m scripts.fetch_dumps --only ol_works  # 4.0GB, the cheaper one
uv run python -m scripts.fetch_dumps --only ol_editions
```

Safe to interrupt and re-run; it resumes from `.part` rather than restarting. Note the
`-m` form — `bookrec` isn't installed as a package, so `python scripts/fetch_dumps.py`
cannot import it.

ISFDB is manual: the site returns 403 to automated fetches. Download the most recent
backup from <https://isfdb.org/wiki/index.php/ISFDB_Downloads> by hand and save it as
`data/raw/isfdb.backup.gz`. **This one is on Mike and it gates confirming the real ISFDB
table and column names**, which the design spec makes a precondition for hardening the
loader.

Budget roughly 13GB compressed. The works dump is **4.0GB**, not the 2.9GB
openlibrary.org/developers/dumps claims — assume the editions figure is understated too.

## The next module: `bookrec/openlibrary.py`

Claude's role per PROJECT_PLAN.md's division of labour: the dump parsers only. The SQLite
schema, the normalization, and the dedup rules are Mike's — that is where the design
thinking is. If a task drifts outside the parser, stop and ask.

It can be built and fully tested **before** the downloads finish, against small handwritten
gzipped fixtures, the same way `mysqldump.py` was.

### Verified facts about the format

Confirmed 2026-07-20 by decompressing the first few MB of each real dump — not from
documentation, which was already wrong about file sizes.

Both dumps are gzipped TSV with **five columns**: `type`, `key`, `revision`,
`last_modified`, and a JSON payload.

```
/type/work	/works/OL10000302W	1	2009-12-11T01:57:19.964652	{"title": …}
/type/edition	/books/OL10000114M	3	2025-12-19T15:25:28.239819	{"isbn_13": […], "works": [{"key": "/works/OL…W"}], …}
```

Edition records carry `isbn_10`, `isbn_13`, `publishers`, `publish_date`,
`physical_format`, `number_of_pages`, and a `works` list linking to work keys. Work
records carry `title`, `authors`, `subjects`, `subject_places`, and sometimes
`description`.

**Two gotchas worth writing tests for before writing the parser:**

1. `description` appears in **two different shapes** in the same dump — sometimes a bare
   string, sometimes `{"type": "/type/text", "value": "…"}`. Both were observed within the
   first 35k records. A parser that assumes either shape silently drops the other.
2. `subjects` mixes real tags with prefixed pseudo-tags: `series:Spooksville`,
   `award:hugo_award=1966`, `nyt:mass-market-monthly=…`. Parseable with rules, but they
   are not subjects.

Rough coverage over the first 35,274 work records: **6.5% had a `description`, 66% had
`subjects`**. Treat that as a crude floor, not a finding — the dump is ordered by key, so
that is not a random sample and says nothing about SFF specifically. Producing the real,
band-broken-down number is exactly what the Phase 0 audit exists to do.

### The join needs two passes

ISBNs live on editions; descriptions mostly live on works. So:

1. **Pass over editions** — for each edition whose ISBN is in the ISFDB ISBN set, record
   `isbn → work key` (plus edition-level publisher/format if wanted).
2. **Pass over works** — for the work keys collected in pass 1, pull `description` and
   `subjects`.

Both passes are single sequential reads of a multi-GB gzip, so the parser must stream and
must not accumulate the whole dump. Whether the intermediate ISBN→work map lives in memory
or is staged in SQLite is a normalization decision, i.e. Mike's, not the parser's.

Keep `openlibrary.py` generic in the same way `mysqldump.py` is: yield parsed records for a
requested record type, and let the caller decide what is a book.

### Constraints to carry in

- **Blurb text goes only to `descriptions.db`**, never `books.db`. It is third-party
  copyrighted while the surrounding metadata is CC0/CC BY, and it is never redisplayed —
  embeddings derive from it, explanations come from tags and themes.
- **`descriptions` is deliberately one-to-many.** When several works match one ISFDB
  title, store all of them; the audit reports how often it happens so the resolution rule
  gets chosen from evidence rather than guessed.
- **The parser extracts, it does not filter.** The popularity contamination recorded in the
  Phase 0 findings — bestseller tags in `subject`, award prose inside `description` — must
  be stripped before anything is *embedded*, but stripping it at parse time would destroy
  data `data/raw/` exists to preserve. Filter at Phase 3, not here. Keep the raw text.
- Missing fields become `NULL`, never a crash. Unmatched ISBNs get logged with counts,
  never silently dropped.

## Two things to sort out

- **`CLAUDE.md` is stale.** It predates the metadata-first restructure and still describes
  the old shape: LLM thematic profiles as Phase 2 rather than deferred Phase 6, Open
  Library accessed by API and pagination rather than by bulk dump, and
  `uv run python scripts/<x>.py`, which does not work for `fetch_dumps.py`. Its hard
  constraints section is still good and still correct. Worth a pass — Mike's call, since it
  encodes the working agreement.
- **The ISBN match rate is still the riskiest unknown in the design.** The Phase 0 findings
  already flag that ISBNs are edition-level, not work-level, and that older printings often
  lack them entirely (*A Canticle for Leibowitz* shows none). If the match rate comes back
  poor, the next spec changes direction rather than pressing on. Measure it early.
