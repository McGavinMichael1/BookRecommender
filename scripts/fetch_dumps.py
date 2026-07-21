"""Download and verify the source dumps.

    python -m scripts.fetch_dumps --check          # report status, download nothing
    python -m scripts.fetch_dumps                  # fetch whatever is missing
    python -m scripts.fetch_dumps --only ol_works  # just one

Run it as a module from the repo root, so ``bookrec`` is importable without the
package being installed.

The Open Library dumps are large (~12GB compressed between them) and resumable:
interrupting this and re-running it continues where it stopped. The ISFDB dump
cannot be fetched automatically — the site returns 403 to non-browser requests —
so it is reported with instructions instead.
"""

import argparse
import sys
from pathlib import Path

import httpx

from bookrec.dumps import (
    DUMPS,
    DumpState,
    ManualDownloadRequired,
    fetch,
    record_present_dump,
    verify,
)

DEFAULT_RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
TIMEOUT = httpx.Timeout(30.0, read=120.0)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    raw_dir = Path(args.raw_dir)
    specs = [DUMPS[name] for name in args.only] if args.only else list(DUMPS.values())

    if not args.check:
        _fetch_all(specs, raw_dir)

    return _report(specs, raw_dir)


def _fetch_all(specs, raw_dir: Path) -> None:
    with httpx.Client(timeout=TIMEOUT, follow_redirects=True) as client:
        for spec in specs:
            status = verify(spec, raw_dir)
            if status.state is DumpState.PRESENT:
                continue
            if status.state is DumpState.CORRUPT:
                print(
                    f"{spec.name}: {status.path} is not a valid archive. Delete it and "
                    "re-run — a partial or error-page download will not parse.",
                    file=sys.stderr,
                )
                continue

            try:
                print(f"{spec.name}: fetching {spec.url}", file=sys.stderr)
                fetch(spec, raw_dir, client=client, progress=_progress(spec.name))
                print(file=sys.stderr)
            except ManualDownloadRequired:
                continue  # reported by _report, with instructions


def _report(specs, raw_dir: Path) -> int:
    missing = 0

    for spec in specs:
        status = verify(spec, raw_dir)
        size = f"{status.bytes / 1e9:.2f} GB" if status.bytes else "-"
        print(f"{spec.name:<12} {status.state.value:<8} {size:>10}  {spec.filename}")

        if status.state is not DumpState.PRESENT:
            missing += 1
            if spec.url is None and spec.manual_instructions:
                print()
                print(spec.manual_instructions)
                print()
        else:
            record_present_dump(spec, raw_dir)

    return 1 if missing else 0


def _progress(name: str):
    def report(done: int, total: int) -> None:
        pct = f"{100 * done / total:.1f}%" if total else "?"
        print(f"\r{name}: {done / 1e9:.2f} GB ({pct})", end="", file=sys.stderr)

    return report


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="report status without downloading"
    )
    parser.add_argument(
        "--only",
        type=lambda value: [name.strip() for name in value.split(",")],
        help=f"comma-separated subset of {', '.join(DUMPS)}",
    )
    parser.add_argument("--raw-dir", default=str(DEFAULT_RAW_DIR))
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(main())
