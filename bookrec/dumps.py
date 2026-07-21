"""Acquisition and verification of the source dumps.

This module knows about *files*, not about books — the same posture as
``mysqldump.py``. It locates dumps, downloads the ones that can be downloaded,
and records where each came from.

Two things shape the design:

Downloads are large (the Open Library editions dump is ~9GB compressed), so a
fetch must be resumable and must never leave a truncated file under its final
name. A half-downloaded dump parsed as though it were complete would produce a
plausible-looking but wrong audit, which is the worst failure available here.
Bytes therefore land in ``<name>.part`` and are renamed only on completion.

And ISFDB returns HTTP 403 to automated fetches, so its dump is a manual,
one-time download. That is stated in plain words rather than surfacing as a
mystery HTTP error.

Provenance goes to ``SOURCES.json`` alongside the dumps: ISFDB is CC BY 4.0 and
attribution needs the source and retrieval date, and the audit report needs to
name exactly which dump it describes.
"""

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

import httpx

_CHUNK = 1024 * 1024

# Keyed by suffix: ISFDB publishes .zip, Open Library .gz. Checking a zip against
# the gzip magic would report every good ISFDB download as corrupt.
_MAGIC = {".gz": (b"\x1f\x8b",), ".zip": (b"PK\x03\x04", b"PK\x05\x06")}

Progress = Callable[[int, int], None]


class ManualDownloadRequired(Exception):
    """Raised for a dump that cannot be fetched automatically."""


@dataclass(frozen=True)
class DumpSpec:
    name: str
    filename: str
    url: str | None
    licence: str
    attribution: str
    manual_instructions: str | None = None


class DumpState(Enum):
    MISSING = "missing"
    PARTIAL = "partial"
    PRESENT = "present"
    CORRUPT = "corrupt"


@dataclass(frozen=True)
class DumpStatus:
    spec: DumpSpec
    state: DumpState
    bytes: int
    path: Path


DUMPS: dict[str, DumpSpec] = {
    "ol_editions": DumpSpec(
        name="ol_editions",
        filename="ol_dump_editions_latest.txt.gz",
        url="https://openlibrary.org/data/ol_dump_editions_latest.txt.gz",
        licence="CC0",
        attribution="Open Library (openlibrary.org), metadata dedicated to the public domain under CC0",
    ),
    "ol_works": DumpSpec(
        name="ol_works",
        filename="ol_dump_works_latest.txt.gz",
        url="https://openlibrary.org/data/ol_dump_works_latest.txt.gz",
        licence="CC0",
        attribution="Open Library (openlibrary.org), metadata dedicated to the public domain under CC0",
    ),
    "isfdb": DumpSpec(
        name="isfdb",
        filename="isfdb.backup.zip",
        url=None,
        licence="CC BY 4.0",
        attribution="Internet Speculative Fiction Database (isfdb.org), licensed CC BY 4.0",
        manual_instructions=(
            # Plain ASCII: this is printed to a Windows console, where a cp1252
            # codepage turns an em dash into mojibake.
            "The ISFDB dump must be downloaded by hand - the site returns HTTP 403 to\n"
            "automated fetches.\n"
            "\n"
            "  1. Open https://isfdb.org/wiki/index.php/ISFDB_Downloads in a browser\n"
            "  2. Download the most recent MySQL backup (backup-*.zip)\n"
            "  3. Save it as data/raw/isfdb.backup.zip\n"
            "\n"
            "Then re-run this script to verify it and record its provenance."
        ),
    ),
}


def verify(spec: DumpSpec, raw_dir: Path) -> DumpStatus:
    """Report whether *spec*'s dump is present, partial, missing, or corrupt.

    Cheap by design — it reads two bytes, not the file — so it can run before
    any long job.
    """
    path = raw_dir / spec.filename
    part = _part_path(path)

    if path.exists():
        expected = _MAGIC.get(path.suffix, ())
        with path.open("rb") as fh:
            header = fh.read(max((len(m) for m in expected), default=0))
        state = (
            DumpState.PRESENT
            if any(header.startswith(m) for m in expected)
            else DumpState.CORRUPT
        )
        return DumpStatus(spec, state, path.stat().st_size, path)

    if part.exists():
        return DumpStatus(spec, DumpState.PARTIAL, part.stat().st_size, path)

    return DumpStatus(spec, DumpState.MISSING, 0, path)


def fetch(
    spec: DumpSpec,
    raw_dir: Path,
    *,
    client: httpx.Client,
    progress: Progress | None = None,
) -> Path:
    """Download *spec*'s dump into *raw_dir*, resuming a partial download.

    Returns the path to the completed file. A dump already present is returned
    untouched, so re-running is cheap.
    """
    if spec.url is None:
        raise ManualDownloadRequired(spec.manual_instructions or spec.name)

    path = raw_dir / spec.filename
    if path.exists():
        return path

    raw_dir.mkdir(parents=True, exist_ok=True)
    part = _part_path(path)
    resume_from = part.stat().st_size if part.exists() else 0

    headers = {"Range": f"bytes={resume_from}-"} if resume_from else {}

    with client.stream("GET", spec.url, headers=headers) as response:
        response.raise_for_status()

        # A 200 in answer to a Range request means the server sent the whole
        # file again. Appending that to what we already have would corrupt the
        # dump in a way nothing downstream would notice.
        resuming = resume_from > 0 and response.status_code == 206
        if not resuming:
            resume_from = 0

        digest = _digest_of(part, resume_from) if resuming else hashlib.sha256()
        total = resume_from + int(response.headers.get("Content-Length", 0))
        done = resume_from

        with part.open("ab" if resuming else "wb") as fh:
            # No chunk size: take bytes as they arrive, so an interruption loses
            # only what was in flight rather than up to a whole buffered chunk.
            for chunk in response.iter_bytes():
                fh.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)

    os.replace(part, path)
    record_provenance(spec, path, raw_dir, sha256=digest.hexdigest())
    return path


def record_provenance(
    spec: DumpSpec, path: Path, raw_dir: Path, *, sha256: str
) -> None:
    """Upsert *spec*'s entry in ``SOURCES.json``.

    This is what the audit report cites, and what satisfies ISFDB's CC BY
    attribution requirement.
    """
    sources_file = raw_dir / "SOURCES.json"
    records = (
        json.loads(sources_file.read_text(encoding="utf-8"))
        if sources_file.exists()
        else {}
    )

    records[spec.name] = {
        "filename": spec.filename,
        "url": spec.url,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "bytes": path.stat().st_size,
        "sha256": sha256,
        "licence": spec.licence,
        "attribution": spec.attribution,
    }

    sources_file.write_text(
        json.dumps(records, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def record_present_dump(spec: DumpSpec, raw_dir: Path) -> None:
    """Record provenance for a dump that arrived without going through ``fetch``.

    That means ISFDB, which is downloaded by hand. It is still CC BY 4.0, so it
    still needs attribution recorded — and the audit needs to name the exact file
    it describes.

    Hashing is skipped when an entry already exists: this runs on every status
    check, and re-reading a multi-gigabyte dump each time would make the cheap
    path expensive.
    """
    path = raw_dir / spec.filename
    if not path.exists():
        return

    sources_file = raw_dir / "SOURCES.json"
    if sources_file.exists():
        records = json.loads(sources_file.read_text(encoding="utf-8"))
        if spec.name in records:
            return

    record_provenance(spec, path, raw_dir, sha256=_digest_of(path, path.stat().st_size).hexdigest())


def _part_path(path: Path) -> Path:
    return path.with_name(path.name + ".part")


def _digest_of(part: Path, size: int) -> "hashlib._Hash":
    """Hash the bytes already downloaded, so the 9GB file is never re-read later."""
    digest = hashlib.sha256()
    remaining = size
    with part.open("rb") as fh:
        while remaining > 0:
            chunk = fh.read(min(_CHUNK, remaining))
            if not chunk:
                break
            digest.update(chunk)
            remaining -= len(chunk)
    return digest
