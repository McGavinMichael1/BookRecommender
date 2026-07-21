"""Tests for dump acquisition, verification, and provenance.

No network. ``httpx.MockTransport`` supplies the bytes, so these tests exercise the
real resume logic against real HTTP semantics without downloading gigabytes.

The failure that matters here is a *silently truncated* dump: a 9GB download that
dies at 80% and then gets parsed as though it were complete would produce a
plausible-looking but wrong audit. Hence the ``.part`` staging and the tests that
pin it down.
"""

import gzip
import hashlib
import json

import httpx
import pytest

from bookrec.dumps import (
    DumpSpec,
    DumpState,
    ManualDownloadRequired,
    fetch,
    record_present_dump,
    verify,
)

CONTENT = gzip.compress(b"a line\nanother line\n" * 100)
SPEC = DumpSpec(
    name="ol_works",
    filename="ol_dump_works_latest.txt.gz",
    url="https://openlibrary.org/data/ol_dump_works_latest.txt.gz",
    licence="CC0",
    attribution="Open Library",
)
MANUAL_SPEC = DumpSpec(
    name="isfdb",
    filename="isfdb.backup.gz",
    url=None,
    licence="CC BY 4.0",
    attribution="ISFDB",
    manual_instructions="Download it by hand from https://isfdb.org/wiki/index.php/ISFDB_Downloads",
)


def client_serving(content, *, supports_range=True, fail_after=None):
    """A client whose server returns *content*, optionally honouring Range."""
    requests = []

    def handler(request):
        requests.append(request)
        body = content
        status = 200
        headers = {}

        range_header = request.headers.get("Range")
        if range_header and supports_range:
            start = int(range_header.removeprefix("bytes=").rstrip("-"))
            body = content[start:]
            status = 206
            headers["Content-Range"] = (
                f"bytes {start}-{len(content) - 1}/{len(content)}"
            )

        headers["Content-Length"] = str(len(body))

        if fail_after is None:
            return httpx.Response(status, content=body, headers=headers)

        def truncated():
            yield body[:fail_after]
            raise httpx.ReadError("connection dropped")

        return httpx.Response(status, content=truncated(), headers=headers)

    return httpx.Client(transport=httpx.MockTransport(handler)), requests


def sources(raw_dir):
    return json.loads((raw_dir / "SOURCES.json").read_text())


def test_fetch_writes_the_dump_and_records_provenance(tmp_path):
    client, _ = client_serving(CONTENT)

    path = fetch(SPEC, tmp_path, client=client)

    assert path == tmp_path / SPEC.filename
    assert path.read_bytes() == CONTENT

    record = sources(tmp_path)["ol_works"]
    assert record["url"] == SPEC.url
    assert record["bytes"] == len(CONTENT)
    assert record["sha256"] == hashlib.sha256(CONTENT).hexdigest()
    assert record["licence"] == "CC0"
    assert record["retrieved_at"].endswith("+00:00")


def test_interrupted_fetch_leaves_a_part_file_not_a_finished_one(tmp_path):
    """A truncated dump must never be mistaken for a complete one."""
    client, _ = client_serving(CONTENT, fail_after=50)

    with pytest.raises(httpx.ReadError):
        fetch(SPEC, tmp_path, client=client)

    assert not (tmp_path / SPEC.filename).exists()
    assert (tmp_path / f"{SPEC.filename}.part").read_bytes() == CONTENT[:50]
    assert not (tmp_path / "SOURCES.json").exists()


def test_resume_requests_only_the_missing_bytes(tmp_path):
    client, _ = client_serving(CONTENT, fail_after=50)
    with pytest.raises(httpx.ReadError):
        fetch(SPEC, tmp_path, client=client)

    client, requests = client_serving(CONTENT)
    path = fetch(SPEC, tmp_path, client=client)

    assert requests[-1].headers["Range"] == "bytes=50-"
    assert path.read_bytes() == CONTENT
    assert sources(tmp_path)["ol_works"]["sha256"] == hashlib.sha256(CONTENT).hexdigest()


def test_server_ignoring_range_restarts_instead_of_concatenating(tmp_path):
    """A 200 answer to a Range request means the body is the whole file again.

    Appending it to the existing .part would corrupt the dump in a way nothing
    downstream would notice until the parse failed strangely.
    """
    client, _ = client_serving(CONTENT, fail_after=50)
    with pytest.raises(httpx.ReadError):
        fetch(SPEC, tmp_path, client=client)

    client, _ = client_serving(CONTENT, supports_range=False)
    path = fetch(SPEC, tmp_path, client=client)

    assert path.read_bytes() == CONTENT


def test_a_complete_dump_is_not_downloaded_again(tmp_path):
    """Re-running the fetch script must be cheap and idempotent."""
    (tmp_path / SPEC.filename).write_bytes(CONTENT)

    def refuse(request):
        raise AssertionError("should not have hit the network")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    path = fetch(SPEC, tmp_path, client=client)

    assert path.read_bytes() == CONTENT


def test_fetch_reports_progress(tmp_path):
    client, _ = client_serving(CONTENT)
    seen = []

    fetch(SPEC, tmp_path, client=client, progress=lambda done, total: seen.append((done, total)))

    assert seen[-1] == (len(CONTENT), len(CONTENT))


def test_fetch_refuses_a_manual_only_dump_and_says_how_to_get_it(tmp_path):
    """ISFDB returns 403 to automated fetches. Say so; don't fail cryptically."""
    client, _ = client_serving(CONTENT)

    with pytest.raises(ManualDownloadRequired, match="isfdb.org"):
        fetch(MANUAL_SPEC, tmp_path, client=client)


def test_a_manually_downloaded_dump_gets_provenance_recorded(tmp_path):
    """ISFDB is fetched by hand but still CC BY — attribution needs recording."""
    (tmp_path / MANUAL_SPEC.filename).write_bytes(CONTENT)

    record_present_dump(MANUAL_SPEC, tmp_path)

    record = sources(tmp_path)["isfdb"]
    assert record["sha256"] == hashlib.sha256(CONTENT).hexdigest()
    assert record["url"] is None
    assert record["licence"] == "CC BY 4.0"


def test_recording_a_missing_dump_is_a_no_op(tmp_path):
    record_present_dump(MANUAL_SPEC, tmp_path)

    assert not (tmp_path / "SOURCES.json").exists()


def test_provenance_is_not_recomputed_for_an_already_recorded_dump(tmp_path):
    """Hashing a 9GB dump on every --check run would make the cheap path slow."""
    (tmp_path / MANUAL_SPEC.filename).write_bytes(CONTENT)
    record_present_dump(MANUAL_SPEC, tmp_path)
    first = sources(tmp_path)["isfdb"]["retrieved_at"]

    record_present_dump(MANUAL_SPEC, tmp_path)

    assert sources(tmp_path)["isfdb"]["retrieved_at"] == first


def test_verify_reports_missing(tmp_path):
    status = verify(SPEC, tmp_path)

    assert status.state is DumpState.MISSING
    assert status.bytes == 0


def test_verify_reports_partial_when_only_a_part_file_exists(tmp_path):
    (tmp_path / f"{SPEC.filename}.part").write_bytes(CONTENT[:50])

    status = verify(SPEC, tmp_path)

    assert status.state is DumpState.PARTIAL
    assert status.bytes == 50


def test_verify_reports_present_for_a_complete_gzip(tmp_path):
    (tmp_path / SPEC.filename).write_bytes(CONTENT)

    status = verify(SPEC, tmp_path)

    assert status.state is DumpState.PRESENT
    assert status.bytes == len(CONTENT)


def test_verify_reports_corrupt_when_the_file_is_not_gzip(tmp_path):
    """An HTML error page saved under a .gz name is the realistic version of this."""
    (tmp_path / SPEC.filename).write_bytes(b"<html>403 Forbidden</html>")

    status = verify(SPEC, tmp_path)

    assert status.state is DumpState.CORRUPT


ZIP_SPEC = DumpSpec(
    name="isfdb",
    filename="isfdb.backup.zip",
    url=None,
    licence="CC BY 4.0",
    attribution="ISFDB",
    manual_instructions="Download it by hand from https://isfdb.org/wiki/index.php/ISFDB_Downloads",
)

# The smallest thing that is genuinely a zip: an empty archive is just the
# end-of-central-directory record.
ZIP_CONTENT = b"PK\x05\x06" + b"\x00" * 18


def test_verify_reports_present_for_a_complete_zip(tmp_path):
    """ISFDB publishes its backups as .zip, not .gz. Checking a zip against the
    gzip magic would report every good download as corrupt."""
    (tmp_path / ZIP_SPEC.filename).write_bytes(ZIP_CONTENT)

    status = verify(ZIP_SPEC, tmp_path)

    assert status.state is DumpState.PRESENT


def test_verify_reports_corrupt_when_a_zip_named_file_is_not_zip(tmp_path):
    (tmp_path / ZIP_SPEC.filename).write_bytes(b"<html>403 Forbidden</html>")

    status = verify(ZIP_SPEC, tmp_path)

    assert status.state is DumpState.CORRUPT


def test_registry_expects_the_isfdb_zip_the_site_actually_serves(tmp_path):
    from bookrec.dumps import DUMPS

    assert DUMPS["isfdb"].filename == "isfdb.backup.zip"
    assert "isfdb.backup.zip" in DUMPS["isfdb"].manual_instructions
