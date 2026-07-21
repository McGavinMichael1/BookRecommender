# Handoff — the probes are done; next step is `schema.py`

Date: 2026-07-21
Follows: [the ISBN match-rate probe handoff](2026-07-21-isbn-join-and-audit.md) and
[the metadata ingestion design](../superpowers/specs/2026-07-20-metadata-ingestion-design.md)

## Where things stand

Both Phase 0 measurement gates have been run against the full dumps. **Risk 1 is closed and
risk 2 is confirmed.** Nothing is loaded into SQLite yet — that is deliberately still the next
step, and it is now the first step with real numbers behind it.

- `bookrec/audit.py` — measurement over the raw dumps, 44 tests
- `scripts/probe_isbn_match.py` — the ISFDB↔Open Library join, 19m
- `scripts/probe_blurb_coverage.py` — where descriptive text actually comes from, 20m

Reports live in `data/reports/` (gitignored with the rest of `data/`).

### The ISBN join works

| Measure | Value |
|---|---|
| English canonical NOVELs (the pool) | 172,376 |
| …with at least one ISBN | 155,666 (90.3%) |
| …matched to an Open Library edition | 127,329 |
| **Match rate of ISBN-bearing novels** | **81.8%** |
| Match rate of the whole pool | 73.9% |
| Titles reaching >1 Open Library work | 39,307 (30.9% of matched) |
| ISBN collisions on the ISFDB side | 25,114 (~6% of English ISBNs) |

The design called this join "the riskiest assumption in the design". It holds. ISBN is a sound
key and the question is closed.

Note the ISBN coverage figure: **90.3% at title level**, not the 69.6% the previous handoff's
publication-level figure suggested. A novel needs only one ISBN-bearing printing to be
joinable.

### Blurb coverage is poor, and scales with how often a book was reprinted

| Source | Novels | Of pool |
|---|---|---|
| ISFDB `title_synopsis` | 11,109 | 6.4% |
| Open Library work `description` | 37,524 | |
| Open Library edition `description` | 26,207 | |
| Open Library, either | 38,522 | 22.3% |
| **Union, any source** | **46,245** | **26.8%** |

Overlap: ISFDB only 7,723 · Open Library only 35,136 · both 3,386 · **neither 126,131**.

| Editions | Titles | Covered | Rate |
|---|---|---|---|
| 0 | 893 | 37 | 4.1% |
| 1 | 47,276 | 7,631 | 16.1% |
| 2 | 44,169 | 8,722 | 19.7% |
| 3 | 28,480 | 7,402 | 26.0% |
| 4-6 | 33,040 | 11,177 | 33.8% |
| 7-14 | 14,502 | 7,953 | 54.8% |
| 15+ | 4,016 | 3,323 | 82.7% |

Perfectly monotonic, 16.1% → 82.7%. **This is risk 2, confirmed with a number: the blurbs that
exist describe disproportionately the heavily-reprinted books this recommender is built to look
past.**

The pool-wide 26.8% misleads in both directions, because recommendations never come from the
whole pool. Edition-count percentiles are p10=1, p50=2, p90=7, so a notability band lands in the
middle of that table. Coverage inside plausible bands:

| Band | Coverage |
|---|---|
| Bottom (0-1 editions) | 15.9% |
| 2-6 editions | 25.8% |
| **3-14 editions** | **34.9%** |
| **4-14 editions** | **40.2%** |
| Top (15+) | 82.7% |

**35-40% inside a sensible band** is the figure the design decision rests on.

## Decisions taken

| Decision | Ruling and reason |
|---|---|
| **v1 direction** | **Metadata-only baseline first; blurbs as enrichment.** The blurbs are a genuinely good source where present, but Phase 6 is conditioned on beating a free baseline, so that baseline must be built regardless. It is the one direction that is never wasted work. See "representation asymmetry" below for the second, stronger reason |
| ISBN-less novels (16,710) | **Load them**, NULL blurb. An ISBN filter skews pre-1970 and small-press — popularity bias entering through the corpus boundary rather than the embedding, where nothing is watching for it. It also buys under 10% |
| `titles.title_synopsis` | **`descriptions.db` with a `source` column**, blanket no-redisplay rule. See the provenance finding below — this is now evidence-backed rather than precautionary |
| Open Library **edition** descriptions | **Do not load.** 26,207 novels carry one but only **998** were not already covered by a work description. A whole extra loader path for 0.6pp |
| Open Library multi-work matches | **Store all, resolve later.** No load-time winner-picking; the resolution rule gets chosen from evidence in Phase 2 |
| Notability bucketing | **Bucket on edition count itself, not rank deciles.** See below |

## Newly verified facts

### `title_synopsis` is `int(11)`, a foreign key into `notes`

Not text. The previous handoff listed it among "columns that matter" in a way that implied a
string. Read naively it yields a row of digits, which would look like near-total coverage of
uselessly short text — and would plausibly survive a spot-check. The probe joins through
`notes` (1.35M `mediumtext` rows) in a second pass over the zip.

Generalize this: **an `int(11)` column in the ISFDB dump is a foreign key until proven
otherwise.** `note_id` on `titles` is another one.

### `titles` carries three popularity fields the design never accounted for

```
title_views        int(11) NOT NULL DEFAULT '0'
title_annualviews  int(11) NOT NULL DEFAULT '0'
title_rating       float DEFAULT NULL
```

The hard constraints in CLAUDE.md name Open Library's `subjects` and `description` as the known
popularity leaks. **This is a third vector, in the source treated as the clean one** — and it is
worse-shaped than the Open Library leaks, which are strings that can be grepped for. These are
plain numeric columns sitting next to `title_seriesnum`, and `title_annualviews` is a live hype
signal: current attention, precisely what the recommender exists to ignore.

**Open decision:** whether these load at all. The argument for loading `title_views` and never
embedding it is the edition-count argument (diagnostics, never a feature). The argument against
is that a popularity column you have promised never to use is a liability waiting for a future
`SELECT *`. CLAUDE.md's contamination constraint should name these once ruled.

### Representation asymmetry — the reason blurbs are not simply added where available

The obvious move is "include the blurb wherever there is one; it can only help." It cannot only
help, and the reason is the monotonic curve above.

Blurb availability rises from 16.1% to 82.7% with edition count, so a mixed representation means
**the books with the richer embedding text are the heavily-reprinted ones**. A vector built from
metadata plus 400 words of prose sits in a systematically different region of the space than one
built from metadata alone — so blurb-bearing books tend to look most similar to other
blurb-bearing books, for reasons unrelated to the books resembling each other. Query a
well-known book, get well-known books back.

**This is popularity bias entering through representation quality rather than through any
field.** It is the third instance in this project — after the proposed ISBN filter and the
corpus boundary — and the most dangerous of the three, because there is no field to grep for and
no filter that removes it. It is structural.

It is, however, *measurable*: blurb-bearing books are 26.8% of the pool, so if they turn out to
be, say, 60% of top-10 results, the enriched representation is smuggling popularity in and it
shows up as a number. **That check belongs in the Phase 5 eval design** (Claude's role).

The deferred design question, which decides how Phase 3 stores vectors and is therefore *not* a
Phase 1 decision:

> When book A has a blurb and book B does not, is `similarity(A, B)` a number worth trusting?

Three defensible answers, deliberately left open:

- **One space, accept the noise** — simplest; manage the skew by measuring it.
- **Two vectors per book** — compare blurb-to-blurb where both exist, metadata-to-metadata
  otherwise. Honest, more complex, changes what Phase 3 stores.
- **Metadata for retrieval, blurbs only for re-ranking within the retrieved set** — avoids the
  asymmetry at the recall step, which is where it does the most damage.

None of these changes `schema.py`: `descriptions` stays one-to-many and optional under all three.

### ISFDB synopsis text is dirty, and some of it is lifted publisher copy

Real samples from the dump contain raw HTML (`<P>`, `<br>`, `<i>`), full
`<a href="http://www.isfdb.org/…">` anchors, third-party citation attributions ("— SFE3",
"— The British Science-Fiction Bibliography, 1937"), and — decisively — the literal prefix:

> Publisher's description: …

That is back-cover copy sitting inside a CC BY database. CC BY covers ISFDB's compilation; it
cannot launder text ISFDB never held rights to. The ruling to keep the synopsis in
`descriptions.db` under a blanket no-redisplay rule is therefore evidence-backed, not merely
cautious. The markup also needs stripping before anything is embedded.

### ISFDB's synopsis is flattest across the notability range

3,225 covered novels at 1 edition versus 864 at 15+. In relative terms it is *most* valuable at
the obscure end — exactly where Open Library stops reaching. Its 6.4% headline understates its
usefulness to this project specifically.

### Rank deciles were the wrong tool, and the first breakdown was an artefact

The first blurb run split notability into rank deciles. Seven of ten spanned edition counts 0-3,
so ties broke on `title_id` and the per-decile rates zigzagged with cataloguing order
(18.3% → 14.6% → 18.6% → 31.8% → 8.8% → 33.2%). Re-bucketing on the count value produced the
clean monotonic curve above. `assign_deciles` was removed rather than kept, so the broken
approach cannot be picked up again by accident.

**Read this as a general warning about this corpus:** edition counts are dominated by ties at
1-3, so any rank-based or quantile-based split of the pool will misbehave. Band thresholds in
Phase 2 should be chosen on count values.

## The next step: `bookrec/schema.py` — yours

**Claude's role:** tutoring only — questions and corrections, not DDL. The schema, the
normalization and the dedup rules are the design decisions Phase 1 exists to make.

Open questions, in the order they bite:

- **Grain.** For each table, finish "one row is exactly one ___" with no "and" in it.
- **`editions` key.** ISBN→title is not a function — 25,114 collisions — so any unique index on
  ISBN is dead. `pub_id` is the obvious replacement, but name what a row *is* first: "one
  publication" and "one edition" may not be the same concept.
- **`title_parent = 0`.** `int(11) NOT NULL DEFAULT '0'`; a canonical title carries 0, not NULL,
  so `WHERE title_parent IS NULL` silently returns nothing. Does the sentinel survive into
  SQLite, or does the loader translate it?
- **`title_language`.** An int FK into `languages`. Carry the table, resolve to a string, store
  the code, or filter at load and drop the column? Dropping is hardest to reverse, and
  "no cross-genre support *yet*" is a stated non-goal, not a permanent one.
- **Series on `books`, or a `series` table?** Phase 4 wants to prefer series entry points and
  downweight same-series results.
- **The popularity columns above** — load, or refuse at the door?
- **`descriptions` shape.** One-to-many *and* optional are the same decision, now evidenced:
  roughly one book in four has text, from two largely disjoint sources, arriving many-to-one.

Then `load.py`: idempotent and resumable, variant collapse (72,508 of 272,657 novel records —
26.6%), the English filter via the `languages` join, and storage-side ISBN canonicalization —
which is a *separate* decision from the probe's measurement-only canonicalization, which
deliberately does not validate check digits.

Popularity contamination is **not** stripped in the loader. `subjects` bestseller tags, `nyt:`
and `award:` pseudo-tags, and award prose inside descriptions are all preserved; Phase 3 strips
them at embedding time.

## Carried forward, still unresolved

- **The Open Library canonical-record rule.** 30.9% of matched titles reach more than one work,
  and the tail runs to a single ISFDB title reaching **138**. A rule tuned on the 2-and-3 case
  will do something silently wrong there — a threshold above which a match reads as evidence of
  a bad ISBN rather than a rich book is worth considering.
- **Is a high work-match count fame or artefact?** If it correlates with edition count it is
  fame, and popularity is entering through the description path. Answerable with a query once
  loaded.
- **Whether `title_views`/`title_annualviews`/`title_rating` load at all**, and whether
  CLAUDE.md's contamination constraint should name them.
- **How blurbs re-enter, once the metadata baseline works.** Two vectors per book, or blurbs
  for re-ranking only — see representation asymmetry above. A Phase 3/4 decision, deliberately
  not taken now, because both change what Phase 3 stores and neither is informed by anything
  available yet.
- **Edition counts currently include translations.** A novel published in twelve languages was
  published twelve more times, which is arguably what the notability count should measure — but
  the English-printings-only alternative is defensible and has not been ruled on.
