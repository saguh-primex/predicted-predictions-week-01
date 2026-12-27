#!/usr/bin/env python3
"""Grader entrypoint: copy PREDICTED.json from the repo root to /output.

Offline-safe: performs no network calls, never raises, and always exits 0.
"""

import os
import shutil
import sys
from pathlib import Path


def main():
    repo_root = Path(__file__).resolve().parent
    src_candidates = [repo_root / "PREDICTED.json", Path.cwd() / "PREDICTED.json"]
    dst_dir = Path("/output")
    dst = dst_dir / "PREDICTED.json"
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        print(f"warning: could not create {dst_dir}: {exc}", file=sys.stderr)
    for src in src_candidates:
        try:
            if src.is_file():
                shutil.copyfile(src, dst)
                print(f"copied {src} -> {dst}")
                return 0
        except Exception as exc:
            print(f"warning: copy {src} -> {dst} failed: {exc}", file=sys.stderr)
    print("warning: PREDICTED.json not found or not copied", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"warning: unexpected error: {exc}", file=sys.stderr)
    sys.exit(0)
