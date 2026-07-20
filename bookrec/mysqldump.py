"""Streaming reader for MySQL dump files.

The ISFDB database is distributed as a mysqldump backup, and this project has no
MySQL server to load it into. Rather than installing one for what is a single
offline conversion, the dump is parsed directly.

This module knows nothing about books. It takes a dump and a set of table names and
yields rows, which is what makes it testable against tiny handwritten fixtures
instead of a multi-gigabyte file.

Values come back as ``str`` or ``None``. No type coercion happens here — the dump's
own column types are not consulted, and callers know better than this module what a
given field should become.

Assumes the default mysqldump output form (``INSERT INTO `t` VALUES (...),(...)``).
Dumps written with ``--complete-insert``, which name columns per statement, are not
supported; nothing this project consumes uses that form.
"""

import re
from collections.abc import Iterable, Iterator
from typing import TextIO

_CREATE_RE = re.compile(r"CREATE\s+TABLE\s+`([^`]+)`\s*\(", re.IGNORECASE)
_INSERT_RE = re.compile(r"INSERT\s+INTO\s+`([^`]+)`\s+VALUES\s*", re.IGNORECASE)

# Escape sequences mysqldump emits. Anything else after a backslash is a literal.
_ESCAPES = {
    "0": "\0",
    "b": "\b",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "Z": "\x1a",
    "\\": "\\",
    "'": "'",
    '"': '"',
}

Row = tuple[str, dict[str, str | None]]


def parse_dump(fh: TextIO, tables: Iterable[str]) -> Iterator[Row]:
    """Yield ``(table_name, row)`` for every row belonging to *tables*.

    Column names are taken from each table's ``CREATE TABLE``, so that statement
    must precede its rows — which is how mysqldump orders its output.
    """
    wanted = set(tables)
    columns: dict[str, list[str]] = {}

    for statement in _statements(fh):
        stripped = statement.lstrip()

        if match := _CREATE_RE.match(stripped):
            table = match.group(1)
            if table in wanted:
                columns[table] = _column_names(stripped[match.end() :])
            continue

        if not (match := _INSERT_RE.match(stripped)):
            continue

        table = match.group(1)
        if table not in wanted:
            continue

        if table not in columns:
            raise ValueError(
                f"INSERT INTO `{table}` appeared before its CREATE TABLE, "
                "so its column names are unknown"
            )

        names = columns[table]
        for values in _parse_values(stripped[match.end() :]):
            if len(values) != len(names):
                raise ValueError(
                    f"`{table}`: expected {len(names)} columns, got {len(values)}. "
                    "Rows would be silently misaligned."
                )
            yield table, dict(zip(names, values))


def _statements(fh: TextIO) -> Iterator[str]:
    """Split the dump into statements on semicolons outside string literals.

    Statements are not lines: a string value may contain raw newlines, and a
    single extended INSERT may be megabytes long. Reading is still incremental,
    so memory holds one statement rather than the whole file.
    """
    buffer: list[str] = []
    in_string = False
    escaped = False

    for chunk in fh:
        start = 0
        for i, char in enumerate(chunk):
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == "'":
                    in_string = False
            elif char == "'":
                in_string = True
            elif char == ";":
                buffer.append(chunk[start:i])
                yield "".join(buffer)
                buffer = []
                start = i + 1
        buffer.append(chunk[start:])

    if remainder := "".join(buffer).strip():
        yield remainder


def _column_names(body: str) -> list[str]:
    """Extract column names from a CREATE TABLE body.

    Index and constraint clauses (``PRIMARY KEY``, ``KEY``, ``UNIQUE KEY``,
    ``CONSTRAINT``) sit among the column definitions. Only column definitions
    begin with a backtick, which is what distinguishes them — counting a KEY
    clause as a column would misalign every row in the table.
    """
    names = []
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("`"):
            names.append(line[1 : line.index("`", 1)])
    return names


def _parse_values(text: str) -> Iterator[list[str | None]]:
    """Parse the ``(...),(...)`` tuple list following VALUES."""
    i, end = 0, len(text)

    while i < end:
        while i < end and text[i] in " \t\r\n,":
            i += 1
        if i >= end or text[i] != "(":
            return

        i += 1
        row: list[str | None] = []

        while True:
            while i < end and text[i] in " \t\r\n":
                i += 1
            if i >= end:
                raise ValueError("Unterminated row in VALUES list")

            if text[i] == "'":
                value, i = _read_quoted(text, i)
            else:
                value, i = _read_bare(text, i)
            row.append(value)

            while i < end and text[i] in " \t\r\n":
                i += 1
            if i >= end:
                raise ValueError("Unterminated row in VALUES list")

            if text[i] == ",":
                i += 1
                continue
            if text[i] == ")":
                i += 1
                break

        yield row


def _read_quoted(text: str, i: int) -> tuple[str, int]:
    """Read a quoted string starting at the opening quote."""
    i += 1
    chars: list[str] = []
    end = len(text)

    while i < end:
        char = text[i]
        if char == "\\":
            # A trailing escaped backslash is the classic parser killer: read
            # naively it escapes the closing quote and the scan runs off into
            # the rest of the file.
            following = text[i + 1] if i + 1 < end else ""
            chars.append(_ESCAPES.get(following, following))
            i += 2
        elif char == "'":
            if i + 1 < end and text[i + 1] == "'":
                chars.append("'")  # doubled-quote escape
                i += 2
            else:
                return "".join(chars), i + 1
        else:
            chars.append(char)
            i += 1

    raise ValueError("Unterminated string literal")


def _read_bare(text: str, i: int) -> tuple[str | None, int]:
    """Read an unquoted token — a number, or the NULL keyword."""
    start = i
    end = len(text)
    while i < end and text[i] not in ",)":
        i += 1

    token = text[start:i].strip()
    return (None if token.upper() == "NULL" else token), i
