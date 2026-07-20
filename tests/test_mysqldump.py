"""Tests for the streaming mysqldump parser.

These fixtures are deliberately tiny and handwritten. The parser is the highest-risk
module in the ingestion pipeline: if it fails, it fails on string escaping, and it
does so silently — producing plausible-looking rows with corrupted text. Every
escaping case mysqldump can emit gets an explicit test here.
"""

import io

import pytest

from bookrec.mysqldump import parse_dump

TITLES_DDL = """\
DROP TABLE IF EXISTS `titles`;
CREATE TABLE `titles` (
  `title_id` int(11) NOT NULL AUTO_INCREMENT,
  `title_title` varchar(255) NOT NULL,
  `title_parent` int(11) DEFAULT NULL,
  PRIMARY KEY (`title_id`),
  KEY `titles_title` (`title_title`)
) ENGINE=MyISAM DEFAULT CHARSET=utf8;
"""


def parse(text, tables):
    return list(parse_dump(io.StringIO(text), tables))


def test_parses_columns_from_create_table_and_yields_dicts():
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'Dune',NULL);\n"

    assert parse(dump, {"titles"}) == [
        ("titles", {"title_id": "1", "title_title": "Dune", "title_parent": None})
    ]


def test_key_and_constraint_lines_are_not_treated_as_columns():
    """PRIMARY KEY / KEY lines sit alongside column definitions in the DDL.

    If they were counted as columns, every row would silently misalign.
    """
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'Dune',NULL);\n"
    (_, row), = parse(dump, {"titles"})

    assert list(row) == ["title_id", "title_title", "title_parent"]


def test_skips_tables_not_requested():
    dump = (
        TITLES_DDL
        + "INSERT INTO `titles` VALUES (1,'Dune',NULL);\n"
        + "DROP TABLE IF EXISTS `notes`;\n"
        + "CREATE TABLE `notes` (\n  `note_id` int(11) NOT NULL\n) ENGINE=MyISAM;\n"
        + "INSERT INTO `notes` VALUES (7);\n"
    )

    assert [table for table, _ in parse(dump, {"titles"})] == ["titles"]


def test_multi_row_insert():
    """mysqldump packs many rows into one extended INSERT by default."""
    dump = TITLES_DDL + (
        "INSERT INTO `titles` VALUES (1,'Dune',NULL),(2,'Dune Messiah',1),"
        "(3,'Children of Dune',1);\n"
    )
    rows = [row for _, row in parse(dump, {"titles"})]

    assert [r["title_title"] for r in rows] == [
        "Dune",
        "Dune Messiah",
        "Children of Dune",
    ]
    assert [r["title_parent"] for r in rows] == [None, "1", "1"]


def test_multiple_insert_statements_accumulate():
    dump = TITLES_DDL + (
        "INSERT INTO `titles` VALUES (1,'Dune',NULL);\n"
        "INSERT INTO `titles` VALUES (2,'Neuromancer',NULL);\n"
    )

    assert [row["title_title"] for _, row in parse(dump, {"titles"})] == [
        "Dune",
        "Neuromancer",
    ]


def test_null_is_none_but_quoted_null_is_a_string():
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'NULL',NULL);\n"
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == "NULL"
    assert row["title_parent"] is None


def test_escaped_single_quote():
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'Ender\\'s Game',NULL);\n"
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == "Ender's Game"


def test_escaped_backslash_at_end_of_string():
    """A trailing escaped backslash is the classic parser killer.

    A naive scanner reads the backslash as escaping the closing quote and runs on
    into the rest of the file.
    """
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'back\\\\',NULL);\n"
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == "back\\"
    assert row["title_parent"] is None


def test_escaped_newline_sequence():
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'two\\nlines',NULL);\n"
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == "two\nlines"


def test_literal_newline_inside_string_spans_physical_lines():
    """Statements are not lines. A string may contain a raw newline."""
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'two\nlines',NULL);\n"
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == "two\nlines"


def test_semicolon_and_parens_inside_string_do_not_end_the_statement():
    dump = TITLES_DDL + (
        "INSERT INTO `titles` VALUES (1,'Who Goes There?); Or, The Thing',NULL);\n"
    )
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == "Who Goes There?); Or, The Thing"


def test_comma_inside_string_does_not_split_values():
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'Stars, My Destination',2);\n"
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == "Stars, My Destination"
    assert row["title_parent"] == "2"


def test_empty_string_is_not_null():
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'',NULL);\n"
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == ""


def test_unicode_survives_round_trip():
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'Solaris — Lem',NULL);\n"
    (_, row), = parse(dump, {"titles"})

    assert row["title_title"] == "Solaris — Lem"


def test_insert_before_create_table_is_an_error():
    """Column names come from the DDL, so rows arriving first cannot be mapped."""
    dump = "INSERT INTO `titles` VALUES (1,'Dune',NULL);\n"

    with pytest.raises(ValueError, match="titles"):
        parse(dump, {"titles"})


def test_column_count_mismatch_is_an_error():
    """Silent misalignment is the worst failure mode. Fail loudly instead."""
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'Dune');\n"

    with pytest.raises(ValueError, match="column"):
        parse(dump, {"titles"})


def test_is_streaming_not_buffering():
    """The real dump does not fit comfortably in memory; rows must arrive lazily."""
    dump = TITLES_DDL + "INSERT INTO `titles` VALUES (1,'Dune',NULL),(2,'Hyperion',1);\n"
    rows = parse_dump(io.StringIO(dump), {"titles"})

    assert next(rows)[1]["title_title"] == "Dune"
    assert next(rows)[1]["title_title"] == "Hyperion"
