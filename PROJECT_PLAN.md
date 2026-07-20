# Book Recommendation System — Project Plan

## Goal
Build a content-based book recommendation system for SFF (and beyond) that clusters/recommends based on actual book content and themes — not popularity signals or noisy user reviews. Hybrid approach: structured metadata + LLM-synthesized thematic profiles, embedded and clustered/searched via similarity.

## Core hypothesis
Popularity-driven recs (collaborative filtering, "people who bought X also bought Y") surface the same bestsellers repeatedly. A content-first approach — grounded in genre-aware metadata plus a distilled thematic fingerprint of each book — should surface genuinely similar but less-hyped titles.

## Why this approach (context for future-me / Claude Code)
- Full text of modern in-copyright books isn't available via API at scale. TF-IDF/embeddings over full prose isn't viable for recent titles.
- Goodreads-style review text is noisy and inconsistent in quality/depth.
- ISFDB-style metadata is unusually rich for SFF specifically (subgenre, award history, series structure) — a strong proxy signal on its own.
- LLM-generated thematic profiles (tone, pacing, themes, prose style, comparable works) act as a stand-in for "content" without needing raw text, and can be made consistent across books in a way ad hoc reviews aren't.

---

## Phase 0 — Scoping & data audit (do this myself, low risk of getting stuck)
- [ ] Define the seed corpus: start narrow — SFF only, ~200–500 books, mix of classic + modern, mix of popular + midlist
- [ ] Manually inspect what ISFDB / Open Library / Google Books actually return for a handful of test titles (including Sun Eater) to see real field coverage before building anything
- [ ] Decide storage: flat JSON/CSV to start, migrate to SQLite/Postgres once schema stabilizes

**Claude's role:** sanity-check field coverage/gaps once I've pulled sample records; help me decide if a field is worth keeping.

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

## Phase 1 — Metadata ingestion pipeline
- [ ] Script to pull metadata per book from Open Library API (primary — broadest coverage, generous free access) and ISFDB (secondary — better SFF-specific tagging, no clean API so likely scraping their DB dump)
- [ ] Normalize into a single schema: title, author, series, subgenre tags, publication year, award history, POV/narrator info (where available), short blurb
- [ ] Handle missing/inconsistent fields gracefully — this data will be messy

**Claude's role:** help with the Open Library API request/pagination logic and ISFDB dump parsing (I'm unfamiliar with both) — I'll write the schema design and normalization logic myself.

---

## Phase 2 — LLM thematic profile generation
- [ ] Design a fixed prompt template that extracts a structured profile per book: themes, tone, pacing, prose style, setting type, comparable authors/works, content warnings if relevant
- [ ] Output as structured JSON (not free text) so it's directly embeddable/filterable
- [ ] Run against seed corpus, spot-check outputs for consistency and hallucination (LLMs can invent plot details — need a verification pass, at least for well-known books)
- [ ] Decide on caching strategy so I'm not re-generating profiles on every run

**Claude's role:** help design the prompt template and JSON schema for structured output; help me think through hallucination-checking strategy (this is the trickiest/least familiar part).

**Open question to revisit:** for very obscure books, LLM knowledge may be thin — flag low-confidence profiles rather than silently generating fiction.

---

## Phase 3 — Embedding + similarity
- [ ] Combine metadata fields + LLM thematic profile into a single text representation per book
- [ ] Generate embeddings (sentence-transformers to start — free, local, no API cost while iterating)
- [ ] Build similarity search (cosine similarity nearest-neighbor first; revisit clustering/HDBSCAN once corpus is bigger)
- [ ] Popularity-agnostic by construction — no popularity signal enters the embedding at all (worth verifying this stays true as fields get added)

**Claude's role:** help me pick/set up sentence-transformers and get a first embedding pipeline running — new territory for me.

---

## Phase 4 — Query interface (minimal)
- [ ] CLI script: input a book title → output top-N similar books with short "why similar" explanation
- [ ] "Why similar" explanation should reference the actual shared metadata/theme fields, not just a similarity score, so results are interpretable
- [ ] Explicit dedup/downweighting of same-author, same-series results (want *similar* books, not just sequels)

**Claude's role:** I'll build the core logic; may ask for help structuring the explanation-generation step.

---

## Phase 5 — Evaluation (the hard, unglamorous part)
- [ ] No ground truth exists for "good recommendation" — need a manual eval set: pick 10–15 books I know well, manually judge whether outputs feel right
- [ ] Compare against a naive baseline (e.g. same-subgenre-tag lookup) to confirm the pipeline is actually adding value over trivial filtering
- [ ] Track failure modes explicitly (e.g. surfacing only same-author works, missing obvious comps, over-indexing on setting vs. theme)

**Claude's role:** help me think through eval methodology — this is the part most people skip and I don't want to skip it.

---

## Stack (tentative, subject to change as I learn)
- Python
- `sentence-transformers` for embeddings
- `requests` / `httpx` for API calls
- SQLite for storage once past flat files
- Anthropic API for thematic profile generation
- scikit-learn / HDBSCAN for later clustering experiments

## Explicit non-goals for v1
- No UI — CLI only
- No collaborative filtering / user history — content-only by design
- No cross-genre support yet — SFF only until the pipeline is proven
- No full-text ingestion — metadata + LLM profile only, revisit if a legitimate full-text source becomes available
