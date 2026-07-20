# Book Recommendation System — Project Plan

## Goal
Build a content-based book recommendation system for SFF (and beyond) that clusters/recommends based on actual book content and themes — not popularity signals or noisy user reviews. Structured metadata + publisher blurb text, embedded and clustered/searched via similarity. LLM-synthesized thematic profiles are a later enhancement, not a v1 dependency.

## Core hypothesis
Popularity-driven recs (collaborative filtering, "people who bought X also bought Y") surface the same bestsellers repeatedly. A content-first approach — grounded in genre-aware metadata plus descriptive text — should surface genuinely similar but less-hyped titles.

## Why this approach (context for future-me / Claude Code)
- Full text of modern in-copyright books isn't available via API at scale. TF-IDF/embeddings over full prose isn't viable for recent titles.
- Goodreads-style review text is noisy and inconsistent in quality/depth.
- ISFDB-style metadata is unusually rich for SFF specifically (subgenre tags, award history, series structure, edition history) — a strong proxy signal on its own.
- Publisher blurbs are written to describe premise and tone, which is exactly the signal we want, and they're available in bulk.
- LLM thematic profiles could add more — but they cost money per book, so they must *earn* their place by beating a free baseline. That's why they moved to the end.

## Design decisions (see docs/superpowers/specs/ for full rationale)
- **The corpus is derived, not curated.** Hand-picking books biases the corpus toward books I already like — fatal for a project about escaping recommendation bias. It comes from the ISFDB dump instead.
- **The candidate pool is complete.** All English SFF novels get ingested (~265k). Any book outside the pool can never be recommended; keeping it complete removes that recall ceiling. Narrowing happens later as a *query*, not a load-time filter.
- **"Not obscure, just not over-recommended" is a band**, expressed via edition count — established without being hyped. Band thresholds get chosen from the real distribution, not guessed.
- **Everything is offline bulk ETL.** Both ISFDB and Open Library publish dumps. No crawling, no rate limits, no API keys.
- **Blurb text is stored separately and never redisplayed.** It's third-party copyrighted even though the surrounding metadata is CC BY / CC0. Embeddings derive from it; explanations are generated from tags and themes.

## Division of labour
Each phase below carries a **Claude's role** note. These are deliberate and load-bearing, not decoration — keep them when the plan is restructured.

The rule behind them: Claude takes work that is unfamiliar-but-mechanical (parsing formats I don't know, wiring up libraries), and I take the design decisions and the parts where wrestling with the problem is the point. Schema design, normalization, dedup rules, and evaluation judgements are mine. If a task would leave me depending on code I don't understand at a layer that matters, it's mine.

---

## Phase 0 — Acquisition & data audit
- [ ] Download the ISFDB dump (manual — the site 403s automated fetches) and the Open Library monthly dumps
- [ ] Confirm the real table/column names against the dump before hardening anything against them
- [ ] Report field coverage **by notability band** — especially tag and blurb coverage

**Why it's the gate:** if midlist books turn out to be sparsely tagged, the whole approach needs rethinking now rather than at Phase 5.

**Claude's role:** build the fetch/verify tooling and generate the coverage report. I decide which fields are worth keeping and what the findings mean.

### Phase 0 findings (2026-07-03) — Open Library + ISFDB inspected; Google Books still pending

Titles tested: *Empire of Silence*, *Dune*, *The Shadow of the Torturer* / *Shadow & Claw*, *Wasp* (1957); ISFDB pages also for *A Canticle for Leibowitz* and *Dungeon Crawler Carl*.

**Open Library** (`search.json` with `fields=key,title,author_name,first_publish_year,subject,description`):
- Coverage floor is better than feared — even a 1957 midlist title (*Wasp*) returned real subject tags and a description. Haven't yet found a true null case.
- `subject` is a mixed bag: genuinely thematic tags ("unconventional warfare", "Gladiators") next to junk ("Fiction", "Fiction, science fiction, general").
- **Popularity contamination:** bestseller tags ("New York Times bestseller", "nyt:mass-market-monthly=…") appear inside `subject`, and prestige language appears inside `description` prose (Dune's description names its Hugo/Nebula wins). Both leak popularity signal into anything embedded from these fields — must be filtered or the popularity-agnostic guarantee silently breaks.
- Awards exist only as ad hoc strings in `subject` ("award:hugo_award=1966") — parseable with rules, not structured.
- **Duplicate Work records for the same book:** *Empire of Silence* appeared under two different work keys; the *Shadow of the Torturer* solo record was nearly bare while the *Shadow & Claw* omnibus record was rich. Need a canonicalization rule for "which record is the book."
- Descriptions are edition-dependent in tone and quality (library-neutral vs. back-cover marketing copy).

**ISFDB** (manual site inspection — no JSON API; getting the data means the DB dump or scraping):
- Structured fields are reliable and better than OL: Series + Series Number, and a proper Awards table (place/year/category) — it had a 2026 Clarke nomination OL knew nothing about.
- Folksonomy tags are a lottery: rich for cataloguer-loved classics (*Canticle*: ~30 specific tags like "nuclear war", "canonization", "set in 3700s") but near-empty even for currently popular books (*Dungeon Crawler Carl*: one tag, one vote). Tag depth tracks decades of cataloguer attention and canon-list inclusion, not sales — useful where present, but can't be relied on.

**Synthesis:** no single metadata source provides consistent thematic depth on demand. The structured skeleton (title/author/year/series/awards) is solidly coverable by OL + ISFDB combined; thematic signal is patchy in both. This is the evidence for why Phase 2 exists: the LLM thematic profile is the thematic backbone, not a supplement — metadata provides structure and grounding, the profile provides the content signal.

**New open questions raised by Phase 0:**
- Entity resolution across sources: how to match the same book between OL, ISFDB, and Google Books? ISBNs are edition-level not work-level, and older publications often lack them entirely (*Canticle*'s early printings show none). Title+author fuzzy matching is error-prone (see omnibus problem).
- Canonical-record rule for OL's duplicate/multi-edition works.
- Recommendation unit and series position: with ISFDB series numbers available, prefer recommending series entry points (book 1) over mid-series volumes.
- Translations appear as separate records (e.g. *Das Imperium der Stille*) — probably filter to English-language originals early.

---

## Phase 1 — Ingestion pipeline
- [ ] Pure-Python streaming parser for the mysqldump (no MySQL/Docker install needed)
- [ ] Open Library dump reader (gzipped TSV with JSON payload)
- [ ] Normalize into SQLite: books, aliases, authors, tags, awards, publishers, editions, descriptions
- [ ] Join the two sources on ISBN — **the riskiest assumption in the design**; match rate is a required audit output
- [ ] Collapse variant titles to their canonical parent, or edition counts split across duplicates and the notability signal is corrupted
- [ ] Handle missing/inconsistent fields gracefully — this data will be messy

**Claude's role:** the dump parsers only (mysqldump and Open Library) — unfamiliar formats, and low learning value for me. **I write the SQLite schema, the normalization, and the dedup rules myself.** That's where the design thinking is and where the data's messiness actually teaches me something.

---

## Phase 2 — Metadata & text feature analysis
- [ ] Which fields are actually populated, and which carry signal?
- [ ] How do tags, blurbs, awards, and series structure relate to each other?
- [ ] Choose the notability band thresholds from the real edition-count distribution
- [ ] Decide what goes into the text representation for embedding

**Claude's role:** run queries and stats on request. The judgement calls — which fields carry signal, where the band thresholds land — are mine.

---

## Phase 3 — Embedding + similarity
- [ ] Combine metadata fields + blurb text into a single representation per book
- [ ] Generate embeddings (sentence-transformers — free, local, no API cost)
- [ ] Similarity search (cosine nearest-neighbor first; revisit clustering/HDBSCAN once it works)
- [ ] Popularity-agnostic *inside the embedding* — edition count is used for selection and ranking, never as a feature. Worth re-verifying as fields get added.

**Claude's role:** help me pick and set up sentence-transformers and get a first pipeline running — new territory for me. I decide what goes into the representation.

---

## Phase 4 — Query interface (minimal)
- [ ] CLI: input a book title → top-N similar books with a short "why similar" explanation
- [ ] Explanations reference shared metadata/theme fields, not just a similarity score — and never quote blurb text
- [ ] Explicit dedup/downweighting of same-author, same-series results (want *similar* books, not sequels)

**Claude's role:** I build the core logic; may ask for help structuring the explanation-generation step.

---

## Phase 5 — Evaluation (the hard, unglamorous part)
- [ ] No ground truth exists for "good recommendation" — manual eval set of 10–15 books I know well
- [ ] Compare against a naive baseline (shared-tag lookup) to confirm the pipeline beats trivial filtering
- [ ] Track failure modes explicitly (only same-author works, missing obvious comps, over-indexing on setting vs. theme)

**Claude's role:** help me think through eval methodology — this is the part most people skip and I don't want to skip it. The judgements about whether a recommendation is good are mine alone.

---

## Phase 6 — LLM thematic profiles (deferred enhancement)
- [ ] Fixed prompt template → structured JSON profile: themes, tone, pacing, prose style, setting type, comparables
- [ ] Run against a subset, spot-check for hallucination (LLMs invent plot details)
- [ ] Flag low-confidence profiles for obscure books rather than silently generating fiction
- [ ] **Must beat the Phase 3 baseline to justify its cost** — that's the whole reason it's last

**Claude's role:** help design the prompt template and JSON schema for structured output, and think through hallucination-checking. I decide whether it earns its place.

---

## Stack
- Python 3.12, `uv`
- Pure-stdlib dump parsing (`gzip`, `sqlite3`, `csv`) — no database server to install
- SQLite for storage, behind a thin interface so Postgres + pgvector is a later swap
- `sentence-transformers` for embeddings
- `httpx` for the Open Library dump download
- scikit-learn / HDBSCAN for later clustering experiments

## Data sources & licensing
- **ISFDB** — CC BY 4.0, commercial use permitted with attribution
- **Open Library** — metadata CC0; bulk users directed to monthly dumps, not the API
- **Publisher blurbs** — third-party copyrighted regardless; stored separately, never redisplayed
- **Google Books** — dropped, restrictive terms

## Explicit non-goals for v1
- No UI — CLI only
- No collaborative filtering / user history — content-only by design
- No cross-genre support yet — SFF only until the pipeline is proven
- No full-text ingestion — metadata + blurbs only
- No LLM calls — deferred to Phase 6
