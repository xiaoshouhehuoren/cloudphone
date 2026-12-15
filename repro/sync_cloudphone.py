#!/usr/bin/env python3
"""Mirror a project working tree into this repository from its git inventory.

Copies every path that `git ls-files -z -co --exclude-standard` reports in
--source (tracked files plus uncommitted additions, minus the project's own
ignores) into --dest, preserving the relative layout. Build output, caches and
secrets the project ignores never enter the repository.
"""
import argparse
import fnmatch
import shutil
import subprocess
import sys
from pathlib import Path


# Paths the project tracks or leaves untracked but that must never enter a
# published snapshot: the board identity table and the one-off SSH helpers
# that carry the live root passphrase.
DEFAULT_EXCLUDES = ("build/wx-identities.conf", "repro/_getscreen*.py")


def inventory(source: Path):
    result = subprocess.run(
        ["git", "ls-files", "-z", "-co", "--exclude-standard"],
        cwd=str(source),
        capture_output=True,
        check=True,
    )
    return [item for item in result.stdout.split(b"\0") if item]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Mirror a working tree by git inventory.")
    parser.add_argument("--source", required=True, help="git working tree to mirror")
    parser.add_argument("--dest", required=True, help="destination directory in this repository")
    args = parser.parse_args(argv)
    source = Path(args.source).resolve()
    dest = Path(args.dest).resolve()
    if not (source / ".git").exists():
        print(f"sync: {source} is not a git working tree", file=sys.stderr)
        return 2
    if dest == source or source in dest.parents:
        print("sync: destination must live outside the source tree", file=sys.stderr)
        return 2
    kept, skipped = [], []
    for item in inventory(source):
        rel = item.decode("utf-8", "surrogateescape")
        if any(fnmatch.fnmatchcase(rel, pattern) for pattern in DEFAULT_EXCLUDES):
            skipped.append(rel)
            continue
        kept.append(item)
    paths = kept
    if dest.exists():
        shutil.rmtree(dest)
    copied, missing, failed = 0, [], []
    for item in paths:
        rel = item.decode("utf-8", "surrogateescape")
        origin = source / rel
        if not origin.is_file():
            missing.append(rel)
            continue
        target = dest / rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, target)
            copied += 1
        except OSError as exc:
            failed.append(f"{rel}: {exc}")
    print(f"sync: copied={copied} missing={len(missing)} failed={len(failed)} skipped={len(skipped)}")
    for name in missing[:10]:
        print(f"sync: missing {name}", file=sys.stderr)
    for name in failed[:10]:
        print(f"sync: failed {name}", file=sys.stderr)
    return 0 if not missing and not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
