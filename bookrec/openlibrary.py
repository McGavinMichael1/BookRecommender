"""Streaming reader for the Open Library bulk dumps.

Open Library asks bulk users to work from its monthly dumps rather than the API,
so the whole ingestion is offline: no keys, no pagination, reproducible. The
dumps are gzipped five-column TSV — ``type``, ``key``, ``revision``,
``last_modified``, and a JSON payload — and they are large: 4GB compressed for
works, 12.5GB for editions. Nothing here may accumulate.

Like ``mysqldump.py``, this module knows nothing about books. It takes a handle
and a set of record types and yields records, which is what makes it testable
against handwritten fixtures rather than a multi-gigabyte file. What counts as a
book, which ISBNs matter, and how work keys join to editions are the caller's
decisions.

Payloads come back exactly as ``json.loads`` returned them. No filtering and no
coercion: the popularity contamination that Phase 0 found in ``subjects``
(bestseller tags, ``nyt:`` and ``award:`` pseudo-tags) has to be stripped before
anything is *embedded*, but stripping it here would destroy what ``data/raw/``
exists to preserve. Likewise ``description`` keeps whichever of its two shapes
the dump used; ``text_value`` is offered for callers that want it flattened.
"""

import gzip
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

_COLUMNS = 5


@dataclass(frozen=True)
class Record:
    """One row of a dump. ``data`` is the JSON payload, untouched."""

    type: str
    key: str
    revision: str
    last_modified: str
    data: dict


def parse_dump(fh: TextIO, types: Iterable[str]) -> Iterator[Record]:
    """Yield records whose type column is in *types*, e.g. ``{"/type/work"}``.

    The type test happens before the JSON parse: a works-only pass over the
    editions dump would otherwise pay to decode 12.5GB of payloads it discards.
    """
    wanted = set(types)

    for number, line in enumerate(fh, start=1):
        line = line.rstrip("\n")
        if not line:
            continue

        # maxsplit: the payload is the last column and may itself contain tabs.
        # Splitting on all of them would shift every field one place left and
        # produce records that look plausible and are wrong.
        columns = line.split("\t", _COLUMNS - 1)

        if columns[0] not in wanted:
            continue

        if len(columns) != _COLUMNS:
            raise ValueError(
                f"line {number}: expected {_COLUMNS} tab-separated columns, "
                f"got {len(columns)}. Rows would be silently misaligned."
            )

        record_type, key, revision, last_modified, payload = columns

        try:
            data = json.loads(payload)
        except json.JSONDecodeError as error:
            raise ValueError(f"line {number} ({key}): invalid JSON payload: {error}") from error

        yield Record(record_type, key, revision, last_modified, data)


def open_dump(path: Path | str) -> TextIO:
    """Open a dump for reading as UTF-8 text."""
    return gzip.open(path, "rt", encoding="utf-8")


def text_value(value: object) -> str | None:
    """Flatten Open Library's two text shapes to a string.

    ``description`` appears both as a bare string and as
    ``{"type": "/type/text", "value": …}`` in the same file, so a caller that
    handles only one shape silently drops the other. Anything else — absent,
    or a shape not seen before — is ``None`` rather than an error: missing
    fields are the normal case in this data.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        inner = value.get("value")
        return inner if isinstance(inner, str) else None
    return None
