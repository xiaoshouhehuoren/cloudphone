#!/usr/bin/env python3
"""Restore Android's default hidden-API policy in an offline image tree.

The only removed assignment is persist.debug.dalvik.vm.core_platform_api_policy.
Nothing is read from or written to a running Android instance. The caller supplies
an extracted image/rootfs directory; existing files are replaced atomically.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import stat
import sys

PROPERTY = "persist.debug.dalvik.vm.core_platform_api_policy"
ASSIGNMENT = re.compile(r"^\s*" + re.escape(PROPERTY) + r"\s*=.*(?:\n|$)", re.MULTILINE)


def remove_assignment(text: str) -> tuple[str, int]:
    """Drop every assignment of the test-only property, preserving other lines."""
    updated, count = ASSIGNMENT.subn("", text)
    return updated, count


def process(root: Path, enable: bool, dry_run: bool) -> int:
    if not root.is_dir() or root.is_symlink():
        raise ValueError("root must be a real offline image directory")
    if root.resolve() == Path(root.anchor):
        raise ValueError("refusing to use a filesystem root")
    changed = 0
    for path in sorted(root.rglob("build.prop")):
        # A symlink would let an offline edit escape the supplied image tree.
        if path.is_symlink() or not path.is_file():
            continue
        original = path.read_text(encoding="utf-8")
        updated, count = remove_assignment(original)
        if not count:
            continue
        changed += count
        print(f"hiddenapi: {path}: remove {count} assignment(s) of {PROPERTY}")
        if not enable or dry_run:
            continue
        mode = stat.S_IMODE(path.stat().st_mode)
        temporary = path.with_name(path.name + ".hiddenapi-tmp")
        try:
            with temporary.open("x", encoding="utf-8", newline="") as handle:
                handle.write(updated)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, mode)
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
    print(f"hiddenapi: assignments_removed={changed} dry_run={dry_run} enabled={enable}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path,
                        help="offline extracted Android image/rootfs directory")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--enable", action="store_true",
                        help="remove the test-only override from the offline tree")
    action.add_argument("--check", action="store_true",
                        help="report assignments without changing files")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        return process(args.root, args.enable, args.dry_run or args.check)
    except (OSError, ValueError) as exc:
        print(f"hiddenapi: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
