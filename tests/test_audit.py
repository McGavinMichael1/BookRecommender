import gzip
import io
import json
import zipfile
from collections import Counter

import pytest

from bookrec import audit


# --- ISBN canonicalization -------------------------------------------------
#
# Both sides of the join are compared in one space: ISBN-13, digits only.
# ISFDB's pub_isbn is varchar(100) free text and largely ISBN-10 for older
# printings, while Open Library splits isbn_10 and isbn_13 into separate
# fields. Comparing raw strings across that would understate the match rate
# badly enough to kill a design that is actually fine.


@pytest.mark.parametrize(
    "raw, expected",
    [
        # ISBN-10 → ISBN-13, check digit recomputed (not carried over).
        ("0441013597", "9780441013593"),
        ("0-306-40615-2", "9780306406157"),
        ("0 441 01359 7", "9780441013593"),
        # The X check digit is a real digit, and may be lower case in free text.
        ("080442957X", "9780804429573"),
        ("080442957x", "9780804429573"),
        # Already 13: normalized, passed through.
        ("9780441013593", "9780441013593"),
        ("978-0-441-01359-3", "9780441013593"),
    ],
)
def test_canonical_isbn13_normalizes_both_forms(raw, expected):
    assert audit.canonical_isbn13(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "none",
        "N/A",
        "0-EMPTY",
        "12345",  # too short to be either form
        "97804410135931",  # too long
    ],
)
def test_canonical_isbn13_rejects_junk(raw):
    """pub_isbn is free text; junk must vanish rather than become a fake key."""
    assert audit.canonical_isbn13(raw) is None


def test_canonical_isbn13_does_not_validate_the_incoming_check_digit():
    """A wrong check digit still normalizes.

    Rejecting it would turn a typo in ISFDB into a silent non-match, which
    reads as "Open Library doesn't have this book" — the exact wrong
    conclusion for this probe to reach.
    """
    assert audit.canonical_isbn13("9780441013590") == "9780441013590"


# --- ISFDB side ------------------------------------------------------------


def _isfdb_zip(path, sql):
    """Write a one-entry zip whose entry name has no extension, as ISFDB's does."""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("cygdrive/c/ISFDB/Backups/backup-MySQL-55-2026-07-18", sql)
    return path


LANGUAGES = """
CREATE TABLE `languages` (
  `lang_id` int(11) NOT NULL,
  `lang_name` varchar(255) DEFAULT NULL,
  PRIMARY KEY (`lang_id`)
);
INSERT INTO `languages` VALUES (17,'English'),(37,'German');
"""

# title_synopsis is int(11) — a foreign key into `notes`, not text. Reading it
# as a string yields a row of digits that looks like a very short synopsis.
NOTES = """
CREATE TABLE `notes` (
  `note_id` int(11) NOT NULL,
  `note_note` mediumtext,
  PRIMARY KEY (`note_id`)
);
INSERT INTO `notes` VALUES
(500,'A synopsis of the canonical novel.'),
(501,'Ein deutscher Klappentext.'),
(502,'   '),
(503,'A note that no title points at.');
"""

TITLES = """
CREATE TABLE `titles` (
  `title_id` int(11) NOT NULL,
  `title_title` varchar(255) DEFAULT NULL,
  `title_ttype` varchar(32) DEFAULT NULL,
  `title_parent` int(11) NOT NULL DEFAULT '0',
  `title_language` int(11) DEFAULT NULL,
  `title_synopsis` int(11) DEFAULT NULL,
  PRIMARY KEY (`title_id`)
);
INSERT INTO `titles` VALUES
(1,'A Canonical Novel','NOVEL',0,17,500),
(2,'A Retitled Edition','NOVEL',1,17,NULL),
(3,'Ein Roman','NOVEL',1,37,501),
(4,'A German Novel','NOVEL',0,37,NULL),
(5,'A Short Story','SHORTFICTION',0,17,NULL),
(6,'Another Canonical Novel','NOVEL',0,17,502);
"""

PUB_CONTENT = """
CREATE TABLE `pub_content` (
  `pubc_id` int(11) NOT NULL,
  `title_id` int(11) DEFAULT NULL,
  `pub_id` int(11) DEFAULT NULL,
  PRIMARY KEY (`pubc_id`)
);
INSERT INTO `pub_content` VALUES
(1,1,100),
(2,2,101),
(3,3,102),
(4,4,103),
(5,5,104),
(6,6,105);
"""

PUBS = """
CREATE TABLE `pubs` (
  `pub_id` int(11) NOT NULL,
  `pub_title` varchar(255) DEFAULT NULL,
  `pub_isbn` varchar(100) DEFAULT NULL,
  PRIMARY KEY (`pub_id`)
);
INSERT INTO `pubs` VALUES
(100,'A Canonical Novel','0441013597'),
(101,'A Retitled Edition','0-306-40615-2'),
(102,'Ein Roman','9783123456780'),
(103,'A German Novel','9783999999990'),
(104,'A Short Story','9781111111110'),
(105,'Another Canonical Novel',NULL);
"""


@pytest.fixture
def isfdb_dump(tmp_path):
    return _isfdb_zip(
        tmp_path / "isfdb.backup.zip", LANGUAGES + NOTES + TITLES + PUB_CONTENT + PUBS
    )


def test_pool_is_english_canonical_novels_only(isfdb_dump):
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    # Titles 1 and 6 only: 4 is German, 5 is not a NOVEL, 2 and 3 are variants
    # that collapse into 1.
    assert pool.pool_titles == {1, 6}


def test_variant_isbns_attribute_to_the_canonical_parent(isfdb_dump):
    """26.6% of novel records are variants; their ISBNs belong to the parent.

    Counting them separately would split one novel's evidence across records —
    the same failure mode that corrupts the edition-count notability signal.
    """
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert pool.isbn_to_title["9780441013593"] == 1  # the canonical's own pub
    assert pool.isbn_to_title["9780306406157"] == 1  # the retitle's pub


def test_non_english_variants_are_reported_separately_not_silently_folded_in(isfdb_dump):
    """A German translation is a variant of an English novel.

    Its ISBN would match an Open Library record carrying a German blurb, which
    is not the blurb this project wants. Folding it into the headline rate
    would overstate usable coverage, so it is counted apart.
    """
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert "9783123456780" not in pool.isbn_to_title
    assert pool.isbn_to_title_any_language["9783123456780"] == 1


def test_titles_without_any_isbn_are_still_in_the_pool(isfdb_dump):
    """30.4% of publications carry no ISBN — the denominator must keep them."""
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert 6 in pool.pool_titles
    assert 6 not in set(pool.isbn_to_title.values())
    assert pool.titles_with_isbn == {1}


def test_non_novel_and_non_pool_isbns_are_excluded(isfdb_dump):
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert "9781111111110" not in pool.isbn_to_title  # short fiction
    assert "9783999999990" not in pool.isbn_to_title  # German canonical


def test_synopsis_is_resolved_through_the_notes_table(isfdb_dump):
    """`title_synopsis` is int(11), an FK into `notes` — not the text itself.

    Read as a string it yields a row of digits, which looks like a very short
    synopsis and would report near-total coverage of useless text.
    """
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert pool.synopsis_lengths == {1: len("A synopsis of the canonical novel.")}
    assert pool.synopsis_samples == ["A synopsis of the canonical novel."]


def test_whitespace_only_synopsis_is_not_coverage(isfdb_dump):
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert 6 not in pool.synopsis_lengths


def test_translated_variant_synopsis_does_not_count(isfdb_dump):
    """Title 3's synopsis is German; the project wants English blurbs."""
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert pool.synopsis_lengths.get(1) != len("Ein deutscher Klappentext.")


def test_edition_counts_come_from_pub_content_including_variants(isfdb_dump):
    """The notability signal: every printing of the work, variants folded in.

    Title 1 has its own publication plus the retitle's and the translation's.
    Counting only the canonical record's own pubs is the split-edition-count
    bug the dedup rule exists to prevent.
    """
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert pool.edition_counts[1] == 3
    assert pool.edition_counts[6] == 1


def test_edition_counts_ignore_titles_outside_the_pool(isfdb_dump):
    pool = audit.collect_isfdb_isbns(isfdb_dump)

    assert set(pool.edition_counts) <= pool.pool_titles


# --- Open Library side -----------------------------------------------------


def _ol_dump(path, records):
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for type_, key, data in records:
            fh.write(f"{type_}\t{key}\t1\t2026-01-01T00:00:00\t{json.dumps(data)}\n")
    return path


def test_editions_match_on_either_isbn_field(tmp_path):
    """isbn_10 and isbn_13 are separate fields; only checking one halves the rate."""
    dump = _ol_dump(
        tmp_path / "editions.txt.gz",
        [
            (
                "/type/edition",
                "/books/OL1M",
                {"isbn_10": ["0441013597"], "works": [{"key": "/works/OL1W"}]},
            ),
            (
                "/type/edition",
                "/books/OL2M",
                {"isbn_13": ["9780306406157"], "works": [{"key": "/works/OL2W"}]},
            ),
        ],
    )

    result = audit.match_openlibrary_editions(dump, {"9780441013593": 1, "9780306406157": 1})

    assert result.works_by_title == {1: {"/works/OL1W", "/works/OL2W"}}
    assert result.matched_editions == 2


def test_unmatched_and_isbnless_editions_are_ignored(tmp_path):
    dump = _ol_dump(
        tmp_path / "editions.txt.gz",
        [
            ("/type/edition", "/books/OL1M", {"isbn_10": ["0441013597"]}),
            ("/type/edition", "/books/OL9M", {"isbn_13": ["9789999999990"]}),
            ("/type/edition", "/books/OL8M", {"title": "No ISBN at all"}),
        ],
    )

    result = audit.match_openlibrary_editions(dump, {"9780441013593": 1})

    assert result.matched_editions == 1
    # An edition with no works array still counts as an ISBN match, but reaches
    # no work — and descriptions live on works.
    assert result.works_by_title == {1: set()}
    assert result.matched_editions_without_work == 1


def test_hyphenated_isbns_in_open_library_still_match(tmp_path):
    """Open Library's isbn fields are not guaranteed clean either."""
    dump = _ol_dump(
        tmp_path / "editions.txt.gz",
        [("/type/edition", "/books/OL1M", {"isbn_10": ["0-441-01359-7"]})],
    )

    result = audit.match_openlibrary_editions(dump, {"9780441013593": 1})

    assert result.matched_editions == 1


def test_one_isfdb_title_can_reach_several_open_library_works(tmp_path):
    """The one-to-many number the design wants evidence on before choosing a rule."""
    dump = _ol_dump(
        tmp_path / "editions.txt.gz",
        [
            (
                "/type/edition",
                "/books/OL1M",
                {"isbn_10": ["0441013597"], "works": [{"key": "/works/OL1W"}]},
            ),
            (
                "/type/edition",
                "/books/OL2M",
                {"isbn_13": ["9780306406157"], "works": [{"key": "/works/OL2W"}]},
            ),
        ],
    )

    result = audit.match_openlibrary_editions(dump, {"9780441013593": 1, "9780306406157": 1})

    assert len(result.works_by_title[1]) == 2


def test_edition_descriptions_are_captured_during_the_matching_pass(tmp_path):
    """Editions carry blurbs too, and the 12.5GB file is already streaming.

    A separate pass for this would double the probe's runtime for data that is
    sitting in the record already being read.
    """
    dump = _ol_dump(
        tmp_path / "editions.txt.gz",
        [
            (
                "/type/edition",
                "/books/OL1M",
                {"isbn_10": ["0441013597"], "description": "Back-cover copy."},
            ),
            (
                "/type/edition",
                "/books/OL2M",
                {
                    "isbn_13": ["9780306406157"],
                    "description": {"type": "/type/text", "value": "A text object."},
                },
            ),
            ("/type/edition", "/books/OL3M", {"isbn_10": ["080442957X"]}),
        ],
    )

    result = audit.match_openlibrary_editions(
        dump,
        {"9780441013593": 1, "9780306406157": 1, "9780804429573": 2},
    )

    assert result.description_lengths == {
        1: max(len("Back-cover copy."), len("A text object.")),
    }
    assert 2 not in result.description_lengths


def test_blank_edition_descriptions_do_not_count(tmp_path):
    dump = _ol_dump(
        tmp_path / "editions.txt.gz",
        [("/type/edition", "/books/OL1M", {"isbn_10": ["0441013597"], "description": "  "})],
    )

    result = audit.match_openlibrary_editions(dump, {"9780441013593": 1})

    assert result.description_lengths == {}


# --- Works side ------------------------------------------------------------


def test_description_coverage_counts_both_description_shapes(tmp_path):
    """Bare string and {"type": "/type/text", "value": …} in the same file.

    In the first 50k works records the bare-string form was only 3% of
    descriptions — exactly the ratio that makes handling one shape look
    correct in a spot-check.
    """
    dump = _ol_dump(
        tmp_path / "works.txt.gz",
        [
            ("/type/work", "/works/OL1W", {"description": "A bare string."}),
            (
                "/type/work",
                "/works/OL2W",
                {"description": {"type": "/type/text", "value": "A text object."}},
            ),
            ("/type/work", "/works/OL3W", {"title": "No description"}),
            ("/type/work", "/works/OL4W", {"description": "Not a work we asked for."}),
        ],
    )

    described = audit.collect_described_works(
        dump, {"/works/OL1W", "/works/OL2W", "/works/OL3W"}
    )

    assert described == {"/works/OL1W", "/works/OL2W"}


def test_blank_descriptions_do_not_count_as_coverage(tmp_path):
    dump = _ol_dump(
        tmp_path / "works.txt.gz",
        [
            ("/type/work", "/works/OL1W", {"description": "   "}),
            ("/type/work", "/works/OL2W", {"description": {"type": "/type/text", "value": ""}}),
        ],
    )

    assert audit.collect_described_works(dump, {"/works/OL1W", "/works/OL2W"}) == set()


def test_work_descriptions_report_their_lengths(tmp_path):
    """A one-line synopsis and a 200-word blurb are not equivalent signal."""
    dump = _ol_dump(
        tmp_path / "works.txt.gz",
        [
            ("/type/work", "/works/OL1W", {"description": "Twelve chars"}),
            ("/type/work", "/works/OL2W", {"description": {"value": "Longer description."}}),
        ],
    )

    lengths = audit.collect_work_descriptions(dump, {"/works/OL1W", "/works/OL2W"})

    assert lengths == {"/works/OL1W": 12, "/works/OL2W": len("Longer description.")}


# --- Notability buckets ----------------------------------------------------


@pytest.mark.parametrize(
    "count, label",
    [(0, "0"), (1, "1"), (2, "2"), (3, "3"), (4, "4-6"), (6, "4-6"), (7, "7-14"), (14, "7-14"), (15, "15+"), (515, "15+")],
)
def test_buckets_key_on_the_edition_count_itself(count, label):
    assert audit.assign_buckets({1: count}) == {1: label}


def test_every_title_lands_in_exactly_one_bucket():
    """Boundaries must not overlap or leave a gap — a title lost between two
    buckets would quietly shrink the denominator it was meant to be judged in.
    """
    counts = {title: title for title in range(0, 60)}

    buckets = audit.assign_buckets(counts)

    assert len(buckets) == 60
    assert set(buckets.values()) <= set(audit.BUCKET_ORDER)


def test_heavy_ties_stay_together_instead_of_splitting_across_boundaries():
    """The failure that killed rank deciles: identical books, different groups."""
    counts = {title: 1 for title in range(20)}

    assert set(audit.assign_buckets(counts).values()) == {"1"}


def test_assign_buckets_handles_an_empty_pool():
    assert audit.assign_buckets({}) == {}


# --- Report ----------------------------------------------------------------


def test_report_rates_are_against_the_right_denominators():
    """Two rates, and conflating them is the way to misread the gate.

    Match rate against the whole pool includes novels ISFDB has no ISBN for at
    all — a ceiling no amount of Open Library coverage can lift. Rate against
    ISBN-bearing novels is the one that says whether the join itself works.
    """
    summary = audit.summarize(
        pool_titles=200,
        titles_with_isbn=150,
        matched_titles=120,
        described_titles=90,
        matched_editions=400,
        matched_editions_without_work=10,
        works_per_title={1: 1, 2: 3},
    )

    assert summary["match_rate_of_pool"] == pytest.approx(0.60)
    assert summary["match_rate_of_isbn_bearing"] == pytest.approx(0.80)
    assert summary["blurb_coverage_of_pool"] == pytest.approx(0.45)


def test_blurb_summary_reports_union_and_overlap():
    """Whether the sources are additive or redundant decides whether the
    loader's second text path earns its complexity."""
    summary = audit.summarize_blurbs(
        pool_titles={1, 2, 3, 4, 5},
        isfdb_titles={1, 2},
        ol_work_titles={2, 3},
        ol_edition_titles={3, 4},
        buckets={1: "1", 2: "1", 3: "2", 4: "2", 5: "2"},
        lengths={},
        samples=[],
    )

    assert summary["covered"] == 4  # title 5 has nothing
    assert summary["union_coverage"] == pytest.approx(0.8)
    assert summary["isfdb_only"] == 1  # title 1
    assert summary["open_library_only"] == 2  # titles 3 and 4
    assert summary["both_sources"] == 1  # title 2


def test_blurb_summary_breaks_coverage_down_by_bucket():
    """Risk 2: if coverage collapses in the low buckets, the blurbs cluster on
    heavily-reprinted books and the midlist goal is in trouble."""
    summary = audit.summarize_blurbs(
        pool_titles={1, 2, 3, 4},
        isfdb_titles=set(),
        ol_work_titles={3, 4},
        ol_edition_titles=set(),
        buckets={1: "1", 2: "1", 3: "15+", 4: "15+"},
        lengths={},
        samples=[],
    )

    by_bucket = summary["coverage_by_bucket"]
    assert by_bucket["1"]["covered"] == 0
    assert by_bucket["1"]["rate"] == 0.0
    assert by_bucket["15+"]["rate"] == pytest.approx(1.0)


def test_bucket_rows_keep_their_natural_order_not_dict_order():
    """Read as a table, '15+' after '1' is the point; alphabetical is not."""
    summary = audit.summarize_blurbs(
        pool_titles={1, 2, 3},
        isfdb_titles=set(),
        ol_work_titles=set(),
        ol_edition_titles=set(),
        buckets={1: "15+", 2: "0", 3: "4-6"},
        lengths={},
        samples=[],
    )

    assert list(summary["coverage_by_bucket"]) == ["0", "4-6", "15+"]


def test_empty_buckets_are_omitted_rather_than_shown_as_zero():
    summary = audit.summarize_blurbs(
        pool_titles={1},
        isfdb_titles=set(),
        ol_work_titles=set(),
        ol_edition_titles=set(),
        buckets={1: "1"},
        lengths={},
        samples=[],
    )

    assert list(summary["coverage_by_bucket"]) == ["1"]


def test_blurb_summary_survives_an_empty_pool():
    summary = audit.summarize_blurbs(
        pool_titles=set(),
        isfdb_titles=set(),
        ol_work_titles=set(),
        ol_edition_titles=set(),
        buckets={},
        lengths={},
        samples=[],
    )

    assert summary["union_coverage"] == 0.0


def test_summarize_survives_an_empty_pool():
    """A zero denominator must report zero, not crash forty minutes in."""
    summary = audit.summarize(
        pool_titles=0,
        titles_with_isbn=0,
        matched_titles=0,
        described_titles=0,
        matched_editions=0,
        matched_editions_without_work=0,
        works_per_title={},
    )

    assert summary["match_rate_of_pool"] == 0.0
    assert summary["match_rate_of_isbn_bearing"] == 0.0
