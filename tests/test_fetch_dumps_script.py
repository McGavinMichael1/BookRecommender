"""Tests for the fetch_dumps entry point.

Only the wiring is tested here — the download behaviour lives in
``tests/test_dumps.py``. What matters is that ``--check`` tells the truth about
what is on disk and says out loud that ISFDB has to be fetched by hand.
"""

import gzip

from scripts.fetch_dumps import main

CONTENT = gzip.compress(b"payload\n")
# ISFDB publishes .zip; an empty archive is just the end-of-central-directory record.
ZIP_CONTENT = b"PK\x05\x06" + b"\x00" * 18


def test_check_reports_everything_missing_and_fails(tmp_path, capsys):
    exit_code = main(["--check", "--raw-dir", str(tmp_path)])

    out = capsys.readouterr().out
    assert exit_code != 0
    assert "missing" in out
    assert "ol_editions" in out and "ol_works" in out and "isfdb" in out


def test_check_explains_the_manual_isfdb_download(tmp_path, capsys):
    main(["--check", "--raw-dir", str(tmp_path)])

    assert "isfdb.org" in capsys.readouterr().out


def test_check_succeeds_once_every_dump_is_present(tmp_path, capsys):
    for name in ("ol_dump_editions_latest.txt.gz", "ol_dump_works_latest.txt.gz"):
        (tmp_path / name).write_bytes(CONTENT)
    (tmp_path / "isfdb.backup.zip").write_bytes(ZIP_CONTENT)

    exit_code = main(["--check", "--raw-dir", str(tmp_path)])

    assert exit_code == 0
    assert "present" in capsys.readouterr().out


def test_only_selects_a_subset(tmp_path, capsys):
    exit_code = main(["--check", "--raw-dir", str(tmp_path), "--only", "ol_works"])

    out = capsys.readouterr().out
    assert exit_code != 0
    assert "ol_works" in out
    assert "ol_editions" not in out
