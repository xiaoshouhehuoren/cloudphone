#!/usr/bin/env python3
"""Compose release/manifest.json from an export directory and its SHA256SUMS."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROLES = ("kernel", "runtime", "apps", "provenance", "android-runtime-template", "android-image")
SUMS_RE = re.compile(r"^[0-9a-f]{64}  (\S+)$")


def die(message: str) -> "None":
    raise SystemExit("build-manifest: " + message)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_sums(path: Path) -> dict[str, str]:
    if not path.is_file():
        die("missing %s" % path.name)
    sums: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        match = SUMS_RE.match(line)
        if not match:
            die("malformed line in SHA256SUMS: %r" % line[:40])
        sums[match.group(1)] = line.split()[0]
    return sums


def build(template: dict, export_dir: Path, repository: str, tag: str, revision: str, built_at: str,
          base_os: dict | None = None) -> dict:
    sums = read_sums(export_dir / "SHA256SUMS")
    manifest = json.loads(json.dumps(template))
    manifest["release"] = {"repository": repository, "tag": tag}
    manifest["source"] = {"revision": revision, "built_at_utc": built_at}
    image_id_file = export_dir / "android-13-fuxi-v14-arm64.image-id"
    assets = []
    for asset in manifest["assets"]:
        role = asset["role"]
        name = asset["name"]
        if role == "base-os":
            if base_os:
                asset.update(base_os)
            assets.append(asset)
            continue
        path = export_dir / name
        if not path.is_file():
            if asset.get("required"):
                die("required asset %s is missing from %s" % (name, export_dir))
            assets.append(asset)
            continue
        if name not in sums:
            die("%s is not listed in SHA256SUMS" % name)
        digest = sha256_file(path)
        if digest != sums[name]:
            die("%s does not match SHA256SUMS" % name)
        asset["sha256"] = digest
        asset["size"] = path.stat().st_size
        asset["url"] = None
        if role == "android-image" and image_id_file.is_file():
            asset["image_id"] = image_id_file.read_text(encoding="utf-8").strip()
        assets.append(asset)
    manifest["assets"] = assets
    return manifest


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="compose release/manifest.json")
    parser.add_argument("--export-dir", required=True, type=Path)
    parser.add_argument("--template", type=Path, default=Path(__file__).with_name("manifest.example.json"))
    parser.add_argument("--repository", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--built-at", required=True)
    parser.add_argument("--base-os-url")
    parser.add_argument("--base-os-sha256")
    parser.add_argument("--base-os-size", type=int)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    template = json.loads(args.template.read_text(encoding="utf-8"))
    base_os = None
    if args.base_os_url or args.base_os_sha256 or args.base_os_size is not None:
        # The base image may be distributed out of band: pin its digest without a URL.
        base_os = {"url": args.base_os_url, "sha256": args.base_os_sha256, "size": args.base_os_size}
        if not base_os["sha256"] or not base_os["size"]:
            die("base-os needs --base-os-sha256 and --base-os-size (url optional)")
    manifest = build(template, args.export_dir, args.repository, args.tag, args.revision, args.built_at, base_os)
    out = args.out or (args.export_dir / "manifest.json")
    out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("wrote %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))