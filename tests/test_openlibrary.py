"""Tests for the Open Library dump parser.

The dumps are 4GB and 12.5GB compressed, so every test here runs against tiny
handwritten fixtures instead — the same posture as ``tests/test_mysqldump.py``.

Two failures matter more than the rest, and both are silent:

A tab inside the JSON payload splitting into a sixth column would shift every
field one place left on that row, producing records that look plausible and are
wrong. And ``description`` arrives in two different shapes in the same file, so
a parser that handles one shape drops the other without complaint.

The third thing pinned down here is what the parser refuses to do: it does not
strip the popularity contamination in ``subjects``, and it does not normalize
``description``. ``data/raw/`` exists to preserve exactly what was published;
filtering happens at embedding time, normalization in the loader.
"""

import gzip
import io

import pytest

from bookrec.openlibrary import Record, open_dump, parse_dump, text_value

WORK = (
    "/type/work\t/works/OL10000302W\t1\t2009-12-11T01:57:19.964652\t"
    '{"title": "Dune", "subjects": ["Science fiction"]}'
)
EDITION = (
    "/type/edition\t/books/OL10000114M\t3\t2025-12-19T15:25:28.239819\t"
    '{"isbn_13": ["9780441013593"], "works": [{"key": "/works/OL10000302W"}]}'
)


def parse(text, types):
    return list(parse_dump(io.StringIO(text), types))


def test_parses_a_work_line_into_its_five_columns():
    (record,) = parse(WORK + "\n", {"/type/work"})

    assert record == Record(
        type="/type/work",
        key="/works/OL10000302W",
        revision="1",
        last_modified="2009-12-11T01:57:19.964652",
        data={"title": "Dune", "subjects": ["Science fiction"]},
    )


def test_skips_record_types_not_requested():
    records = parse(f"{EDITION}\n{WORK}\n", {"/type/work"})

    assert [r.key for r in records] == ["/works/OL10000302W"]


def test_several_requested_types_in_one_pass():
    records = parse(f"{EDITION}\n{WORK}\n", {"/type/work", "/type/edition"})

    assert [r.type for r in records] == ["/type/edition", "/type/work"]


def test_a_tab_inside_the_json_payload_does_not_shift_the_columns():
    """The payload is the last column, so it may contain tabs.

    Splitting on every tab would move each field one place left on that row —
    a corruption that produces plausible-looking records rather than an error.
    """
    line = (
        "/type/work\t/works/OL1W\t1\t2009-12-11T01:57:19\t"
        '{"title": "Dune", "notes": "line one\\tline two"}'
    )
    (record,) = parse(line + "\n", {"/type/work"})

    assert record.key == "/works/OL1W"
    assert record.revision == "1"
    assert record.data["notes"] == "line one\tline two"


def test_too_few_columns_is_an_error_naming_the_line():
    """Silent misalignment is the worst failure available. Fail loudly."""
    dump = f"{WORK}\n/type/work\t/works/OL2W\t1\n"

    with pytest.raises(ValueError, match="line 2"):
        parse(dump, {"/type/work"})


def test_invalid_json_payload_is_an_error_naming_the_line():
    dump = "/type/work\t/works/OL1W\t1\t2009-12-11T01:57:19\t{not json}\n"

    with pytest.raises(ValueError, match="line 1"):
        parse(dump, {"/type/work"})


def test_blank_lines_are_skipped():
    """A trailing newline at end of file is the ordinary case."""
    records = parse(f"{WORK}\n\n", {"/type/work"})

    assert len(records) == 1


def test_malformed_lines_of_an_unrequested_type_are_not_parsed():
    """The editions dump is 12.5GB. Skipping by type must happen before the
    JSON parse, or a works-only pass pays for every edition payload."""
    dump = f"{WORK}\n/type/edition\t/books/OL1M\t1\t2009-12-11\t{{not json}}\n"

    assert len(parse(dump, {"/type/work"})) == 1


def test_records_arrive_lazily_rather_than_all_at_once():
    """A single pass over the real dump must not accumulate it in memory."""
    records = parse_dump(io.StringIO(f"{WORK}\n{EDITION}\n"), {"/type/work", "/type/edition"})

    assert next(records).key == "/works/OL10000302W"
    assert next(records).key == "/books/OL10000114M"


def test_subjects_keep_their_popularity_contamination():
    """Parsers extract; they do not filter.

    Bestseller and award pseudo-tags must survive the parse — stripping them
    here would destroy what ``data/raw/`` exists to preserve. They are filtered
    at embedding time instead.
    """
    line = (
        "/type/work\t/works/OL1W\t1\t2009-12-11T01:57:19\t"
        '{"subjects": ["Science fiction", "New York Times bestseller", '
        '"award:hugo_award=1966", "nyt:mass-market-monthly=2011-05-01"]}'
    )
    (record,) = parse(line + "\n", {"/type/work"})

    assert record.data["subjects"] == [
        "Science fiction",
        "New York Times bestseller",
        "award:hugo_award=1966",
        "nyt:mass-market-monthly=2011-05-01",
    ]


def test_description_is_left_in_whatever_shape_the_dump_used():
    """Normalizing at parse time is the loader's job, not the parser's."""
    line = (
        "/type/work\t/works/OL1W\t1\t2009-12-11T01:57:19\t"
        '{"description": {"type": "/type/text", "value": "A blurb."}}'
    )
    (record,) = parse(line + "\n", {"/type/work"})

    assert record.data["description"] == {"type": "/type/text", "value": "A blurb."}


def test_revision_and_timestamp_are_not_coerced():
    """The dump's own types are not consulted; callers know better than this
    module what a field should become."""
    (record,) = parse(WORK + "\n", {"/type/work"})

    assert record.revision == "1"
    assert isinstance(record.last_modified, str)


def test_text_value_reads_a_bare_string_description():
    assert text_value("A blurb.") == "A blurb."


def test_text_value_reads_a_typed_text_description():
    """Both shapes occur in the same file. Handling one silently drops the other."""
    assert text_value({"type": "/type/text", "value": "A blurb."}) == "A blurb."


def test_text_value_of_a_missing_description_is_none():
    assert text_value(None) is None


def test_text_value_of_an_unexpected_shape_is_none():
    assert text_value({"type": "/type/text"}) is None
    assert text_value(["A blurb."]) is None


def test_open_dump_reads_gzipped_utf8(tmp_path):
    """End to end in the form the real dumps arrive in."""
    path = tmp_path / "ol_dump_works_sample.txt.gz"
    line = (
        "/type/work\t/works/OL1W\t1\t2009-12-11T01:57:19\t"
        '{"title": "Solaris \\u2014 Lem"}'
    )
    path.write_bytes(gzip.compress((line + "\n").encode("utf-8")))

    with open_dump(path) as fh:
        (record,) = parse_dump(fh, {"/type/work"})

    assert record.data["title"] == "Solaris — Lem"
