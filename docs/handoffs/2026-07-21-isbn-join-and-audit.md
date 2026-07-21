# Handoff — next step is the ISBN match-rate probe

Date: 2026-07-21
Follows: [the Open Library parser handoff](2026-07-20-openlibrary-parser.md) and
[the metadata ingestion design](../superpowers/specs/2026-07-20-metadata-ingestion-design.md)

## Where things stand

Both dump parsers are now done, and every dump is on disk.

- `bookrec/mysqldump.py` — streaming mysqldump parser, 17 tests
- `bookrec/openlibrary.py` — streaming five-column TSV+JSON parser, 17 tests. Generic in
  the same way: hand it a set of record types, get records, raw payloads included.
- `bookrec/dumps.py` + `scripts/fetch_dumps.py` — fetch, verify, provenance, 21 tests

`uv run python -m scripts.fetch_dumps --check` reports all three present, and
`SOURCES.json` carries provenance for all three, including ISFDB's CC BY attribution.

| Dump | Size | Notes |
|---|---|---|
| `ol_dump_works_latest.txt.gz` | 4.02 GB | |
| `ol_dump_editions_latest.txt.gz` | 12.49 GB | not the ~9GB previously assumed |
| `isfdb.backup.zip` | 0.36 GB | **zip, not gzip** — see below |

Not done, and still the gate on everything downstream: **nothing is loaded into SQLite,
and the ISBN match rate is still unmeasured.**

## Newly verified facts

### The ISFDB dump is a zip, and its one entry has no `.sql` suffix

The site publishes `.zip`, not the `.gz` the earlier handoff assumed. `dumps.py` now
expects `isfdb.backup.zip` and checks magic bytes per suffix — a renamed zip would fail
gzip verification, and recompressing it would violate the append-only rule for
`data/raw/`.

The archive holds exactly one entry, whose name is a Windows-cygwin path with no
extension, so it cannot be found by suffix:

```
cygdrive/c/ISFDB/Backups/backup-MySQL-55-2026-07-18   1.61 GB uncompressed
```

Read it by taking the first entry rather than guessing a name:

```python
with zipfile.ZipFile("data/raw/isfdb.backup.zip") as archive:
    with archive.open(archive.infolist()[0].filename) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace")
        for table, row in parse_dump(text, {"titles", "pubs"}):
            ...
```

That `TextIOWrapper` line is load-bearing: `mysqldump.parse_dump` takes text, and
`zipfile.open` gives bytes.

### The assumed ISFDB table names are all real

This closes risk 3 in the design spec ("table and column names are assumed, not
confirmed"). 68 tables; all eleven the spec named exist. The columns the loader needs:

| Table | Columns that matter |
|---|---|
| `titles` | `title_id`, `title_title`, `title_ttype`, `title_parent`, `title_language`, `series_id`, `title_seriesnum`, `title_copyright`, `title_synopsis`, `title_storylen`, `title_non_genre` |
| `pubs` | `pub_id`, `pub_title`, `pub_isbn`, `pub_year`, `publisher_id`, `pub_ptype`, `pub_ctype`, `pub_series_id` |
| `pub_content` | `pubc_id`, `title_id`, `pub_id` — the titles↔pubs join, i.e. the edition count |
| `canonical_author` | `title_id`, `author_id`, `ca_status` |
| `authors` | `author_id`, `author_canonical`, `author_legalname`, `author_language` |
| `series` | `series_id`, `series_title`, `series_parent`, `series_parent_position` |
| `tags` / `tag_mapping` | `tag_id`, `tag_name`, `tag_status` / `tag_id`, `title_id`, `user_id` |
| `awards` / `title_awards` | `award_id`, `award_title`, `award_year`, `award_level`, `award_type_id`, `award_cat_id` / `award_id`, `title_id` |

Five things in there are worth noticing before designing the schema. The first three are
from the DDL, not guesses:

- **`title_parent` is `int(11) NOT NULL DEFAULT '0'`.** It is the variant-collapse key the
  dedup rule needs — but a canonical title has `title_parent = 0`, **not NULL**. A
  `WHERE title_parent IS NULL` would silently return nothing, which is the sort of empty
  result that reads as "no data" rather than "wrong predicate."
- **`title_language` is `int(11)`, an FK** into `languages` (`lang_id`, `lang_name`,
  `lang_code`). The English filter is a join, not a string compare.
- **`pub_isbn` is `varchar(100)`** — free text, and far wider than any ISBN needs. Assume
  hyphens, spaces, and outright junk in that column; see the canonicalization note below.
- **`titles.title_synopsis` exists.** ISFDB carries its own synopsis field, which the
  design did not account for — it assumed blurb text came only from Open Library. Worth
  deciding whether it counts as third-party copyrighted blurb text (so `descriptions.db`)
  or as ISFDB CC BY metadata. That is a judgement call, hence yours.
- **`tag_mapping` has a `user_id`**, so tags are per-user votes rather than per-title
  rows. A title's tag list needs a distinct or a count, and the count is the closest
  thing ISFDB gives to tag confidence — relevant to the Phase 0 finding that tag depth
  is a lottery.

### Corpus shape

A full streaming pass of the 1.61 GB dump through `mysqldump.py` — its first run against
real data rather than fixtures, and it completed without a single parse error:

```
titles           2,531,965 total   (SHORTFICTION 743k, ESSAY 397k, INTERIORART 322k, …)
NOVEL              272,657
  canonical        200,149         title_parent = 0
  variants          72,508         26.6% — these collapse into the canonical rows
English NOVEL      201,503         lang_id 17; canonical and variant combined
pubs               954,366
  with an ISBN     664,044         69.6%
```

The plan's "~265k novels out of ~2.47M titles" was a good estimate; the real figures are
272,657 and 2,531,965.

Two of these change how much the later steps matter:

- **72,508 novel records are variants — 26.6% of them.** The design spec warns that
  failing to collapse variants splits a novel's edition count across duplicates and
  corrupts the notability signal. At better than one record in four, that is not an edge
  case; it is the difference between a working notability band and a broken one.
- **30.4% of publications carry no ISBN at all**, so 664,044 ISBNs is the hard ceiling on
  the ISFDB side of the join before Open Library is even consulted. This is risk 1 from
  the design spec, now with a number attached, and it is why the probe below comes before
  the loader.

Note what the English figure does *not* say: 201,503 counts canonical and variant records
together, so it is not the size of the candidate pool. The pool is English ∩ canonical,
which the audit reports properly.

## The next step: measure the ISBN match rate, before writing any schema

The design spec calls the ISFDB↔Open Library ISBN join "the riskiest assumption in the
design," and says that if the rate comes back poor, the next spec changes direction
rather than pressing on. Both prior handoffs say to measure it early.

It can now be measured **without any schema, loader, or SQLite work at all** — both
parsers exist, and the probe is two streaming passes plus a set intersection. That
ordering matters: a poor result invalidates schema work done first, and a good result
costs an afternoon to obtain.

Sketch:

1. Stream `titles` + `pubs` + `pub_content` from the ISFDB zip. Keep the ISBNs belonging
   to English NOVEL titles, canonicalized as described below. Hold `isbn → title_id`.
2. Stream `/type/edition` from the Open Library editions dump, checking each record's
   `isbn_10` and `isbn_13` against that set. Record which ISFDB titles matched, and which
   Open Library work keys they matched to.
3. Report: percentage of ISFDB novels with at least one matching edition, the
   distribution of matches per title, and how many distinct OL works a single ISFDB title
   reaches (the one-to-many number the spec wants evidence on before choosing a
   resolution rule).

**The one trap that would fake a bad result:** ISFDB's `pub_isbn` is largely ISBN-10 for
older printings, while Open Library splits `isbn_10` and `isbn_13` into separate fields —
and the 50k-record sample of the editions dump found 47.4% carrying `isbn_10` against
27.7% carrying `isbn_13`. Comparing raw strings across those would understate the match
rate badly and could kill a design that is actually fine. Canonicalize both sides first:
strip hyphens and spaces, upper-case the `X` check digit, and convert ISBN-10 to ISBN-13
(prefix `978`, recompute the check digit) so everything is compared in one space.

Note that this normalization is a *measurement* device here, not a schema decision — it
lives in the probe, not in the parsers, which stay extract-only.

**Claude's role:** the probe and the report are reporting/measurement work, so they're
Claude's — same lane as `audit.py` in the design spec. The interpretation is yours,
including the call on what rate is good enough to continue.

## Then, in order

1. **`bookrec/schema.py` and `bookrec/load.py` — yours.** The column names above are now
   confirmed, so they can be written against reality. The design decisions the spec names
   are all still open: canonical-record rule for Open Library's duplicate works, how
   variant titles collapse, whether `title_synopsis` counts as blurb text, and where the
   intermediate ISBN→work map lives (memory or a staging table).
2. **`bookrec/audit.py` — Claude's.** Row counts against the dumps' own totals, blurb and
   tag coverage by edition-count decile, the edition-count distribution the notability
   bands get chosen from, and the multi-match count. That report is the Phase 0 gate.

## Carried forward, still unresolved

- **Open Library returns duplicate work records per book**, and omnibus records are often
  richer than solo ones. No canonicalization rule chosen yet.
- **`descriptions` stays one-to-many on purpose.** Store every match; let the audit say
  how often it happens before picking a resolution rule.
- **Popularity contamination is filtered at embedding time, never at parse time.** The
  parsers deliberately preserve `"New York Times bestseller"`, `nyt:` and `award:`
  pseudo-tags, and the award prose inside descriptions. Phase 3 strips them; `data/raw/`
  and the parsed records keep them.
- **Both `description` shapes are confirmed in the wild**, in both dumps — bare string and
  `{"type": "/type/text", "value": …}`. In the first 50k works records the bare-string
  form was only 3% of descriptions, which is exactly the ratio that makes handling one
  shape look correct in a spot-check. `openlibrary.text_value` flattens both.
