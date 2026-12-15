#!/usr/bin/env python3
"""Download and verify locked G98 release assets using only the stdlib."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


CHUNK_SIZE = 1024 * 1024
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
ROLE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PRIVATE_DATA_RE = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----\r?\n"
    rb"(?:[A-Za-z][A-Za-z0-9-]*:[^\r\n]*\r?\n)*[A-Za-z0-9+/]{20,}|"
    rb"PuTTY-User-Key-File-|PRIVATE KEY BLOB",
    re.IGNORECASE,
)
SENSITIVE_NAMES = {
    ".persona-secret",
    "wx-identities.conf",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
}
SENSITIVE_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".ppk",
    ".jks",
    ".keystore",
)
SENSITIVE_KEYS = {
    "apitoken",
    "privatekey",
    "sshprivatekey",
    "tlsprivatekey",
    "proxypassword",
    "proxycredentials",
    "personasecret",
    "githubtoken",
    "ghtoken",
}


class FetchError(Exception):
    """A validation or download failure safe to show to the operator."""


def _normalized_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _reject_sensitive_manifest_values(value, location="manifest") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = _normalized_key(str(key))
            if normalized in SENSITIVE_KEYS:
                raise FetchError(f"sensitive field is forbidden at {location}.{key}")
            _reject_sensitive_manifest_values(child, f"{location}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_sensitive_manifest_values(child, f"{location}[{index}]")
    elif isinstance(value, str) and PRIVATE_DATA_RE.search(value.encode("utf-8")):
        raise FetchError(f"private-key material is forbidden at {location}")


def _validate_asset_name(name) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise FetchError(f"unsafe asset name: {name!r}")
    if name in {".", ".."} or PurePosixPath(name).name != name:
        raise FetchError(f"path traversal is forbidden for asset {name!r}")
    lowered = name.lower()
    if lowered in SENSITIVE_NAMES or lowered.endswith(SENSITIVE_SUFFIXES):
        raise FetchError(f"private keys and identity data are forbidden: {name}")
    return name


def _validate_sha256(value, name: str) -> str:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise FetchError(
            f"asset {name!r} needs a real lowercase SHA-256; replace the example placeholder"
        )
    return value


def _validate_size(value, name: str):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise FetchError(f"asset {name!r} has an invalid size")
    return value


def load_manifest(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as handle:
            document = json.load(handle)
    except json.JSONDecodeError as exc:
        raise FetchError(f"invalid manifest JSON at line {exc.lineno}") from exc
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise FetchError("manifest schema_version must be 1")
    _reject_sensitive_manifest_values(document)
    assets = document.get("assets")
    if not isinstance(assets, list) or not assets:
        raise FetchError("manifest assets must be a non-empty list")
    names = set()
    roles = set()
    for asset in assets:
        if not isinstance(asset, dict):
            raise FetchError("every asset must be an object")
        name = _validate_asset_name(asset.get("name"))
        role = asset.get("role")
        if not isinstance(role, str) or not ROLE_RE.fullmatch(role):
            raise FetchError(f"asset {name!r} has an invalid role")
        if name in names or role in roles:
            raise FetchError(f"duplicate asset name or role: {name} / {role}")
        names.add(name)
        roles.add(role)
        _validate_size(asset.get("size"), name)
    release = document.get("release", {})
    if not isinstance(release, dict):
        raise FetchError("release must be an object")
    repository = release.get("repository")
    tag = release.get("tag")
    if repository is not None and not REPOSITORY_RE.fullmatch(repository):
        raise FetchError("release.repository must be owner/name")
    if tag is not None and (
        not isinstance(tag, str)
        or not tag
        or tag in {".", ".."}
        or any(char in tag for char in "/\\?#")
    ):
        raise FetchError("release.tag is unsafe")
    return document


def asset_url(document: dict, asset: dict) -> str:
    url = asset.get("url")
    if url is None:
        release = document.get("release", {})
        repository = release.get("repository")
        tag = release.get("tag")
        if not repository or not tag:
            raise FetchError(f"asset {asset['name']!r} needs url or release repository/tag")
        quoted_name = urllib.parse.quote(asset["name"], safe="")
        quoted_tag = urllib.parse.quote(tag, safe="")
        url = f"https://github.com/{repository}/releases/download/{quoted_tag}/{quoted_name}"
    if not isinstance(url, str):
        raise FetchError(f"asset {asset['name']!r} has an invalid URL")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"https", "http", "file"}:
        raise FetchError(f"asset {asset['name']!r} uses a forbidden URL scheme")
    if parts.username is not None or parts.password is not None:
        raise FetchError(f"asset {asset['name']!r} URL must not contain credentials")
    if parts.scheme == "file" and parts.netloc not in {"", "localhost"}:
        raise FetchError("file:// assets must be local, not UNC/network paths")
    if parts.scheme != "file" and not parts.hostname:
        raise FetchError(f"asset {asset['name']!r} URL has no host")
    for key, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if _normalized_key(key) in SENSITIVE_KEYS | {"token", "accesstoken"}:
            raise FetchError(f"asset {asset['name']!r} URL must not embed a token")
    return url


def _api_asset_url(document: dict, asset: dict, token: str, timeout: int) -> str:
    """Resolve a private-repository asset through the REST API when the browser path is not available."""
    release = document.get("release") or {}
    repository = release.get("repository")
    tag = release.get("tag")
    if not repository or not tag or not token:
        return ""
    endpoint = "https://api.github.com/repos/%s/releases/tags/%s" % (
        repository,
        urllib.parse.quote(tag, safe=""),
    )
    request = urllib.request.Request(
        endpoint,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "g98-repro-fetch/1",
            "Authorization": "Bearer " + token,
        },
    )
    try:
        with _open_response(request, timeout) as response:
            payload = json.loads(response.read(4 << 20).decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    for item in payload.get("assets") or ():
        if isinstance(item, dict) and item.get("name") == asset.get("name") and item.get("id"):
            return "https://api.github.com/repos/%s/releases/assets/%s" % (repository, item["id"])
    return ""


def _origin(url: str):
    parts = urllib.parse.urlsplit(url)
    default_port = {"https": 443, "http": 80}.get(parts.scheme)
    return (parts.scheme.lower(), parts.hostname, parts.port or default_port)


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never forward credentials to another origin or permit HTTPS downgrade."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.full_url.startswith("https:") and not newurl.startswith("https:"):
            raise FetchError("HTTPS downgrade redirect refused")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and _origin(req.full_url) != _origin(newurl):
            for header in ("Authorization", "Proxy-Authorization", "Cookie"):
                redirected.remove_header(header)
        return redirected


def _hash_and_secret_check(path: Path, expected_sha256: str, expected_size) -> dict:
    digest = hashlib.sha256()
    size = 0
    tail = b""
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
            window = tail + chunk
            if PRIVATE_DATA_RE.search(window):
                raise FetchError(f"private-key material detected in asset {path.name!r}")
            tail = window[-64:]
    actual = digest.hexdigest()
    if expected_size is not None and size != expected_size:
        raise FetchError(f"size mismatch for {path.name}: expected {expected_size}, got {size}")
    if actual != expected_sha256:
        raise FetchError(f"SHA-256 mismatch for {path.name}: expected {expected_sha256}, got {actual}")
    return {"size": size, "sha256": actual}


def _assert_no_private_data(path: Path) -> None:
    tail = b""
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                return
            window = tail + chunk
            if PRIVATE_DATA_RE.search(window):
                raise FetchError(f"private-key material detected in partial asset {path.name!r}")
            tail = window[-64:]


def _fsync_directory(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _request(url: str, token: str, offset: int):
    headers = {
        "Accept": "application/octet-stream",
        "User-Agent": "g98-repro-fetch/1",
    }
    if token and url.startswith(("https://", "http://")):
        headers["Authorization"] = f"Bearer {token}"
    if offset:
        headers["Range"] = f"bytes={offset}-"
    return urllib.request.Request(url, headers=headers)


def _open_response(request, timeout: int):
    opener = urllib.request.build_opener(SafeRedirectHandler())
    return opener.open(request, timeout=timeout)


def _atomic_promote(part: Path, final: Path, sha256: str, size) -> dict:
    result = _hash_and_secret_check(part, sha256, size)
    if final.exists() or final.is_symlink():
        raise FetchError(f"refusing to replace an existing final asset: {final.name}")
    os.replace(part, final)
    _fsync_directory(final.parent)
    return result


TRANSIENT_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, socket.timeout)


def download_asset(document: dict, asset: dict, destination: Path, token="", timeout=120, attempts=8) -> dict:
    """Download an asset, resuming after a broken link instead of aborting the run."""
    name = str(asset.get("name") or "asset")
    last = None
    for attempt in range(1, attempts + 1):
        try:
            return _download_asset_once(document, asset, destination, token=token, timeout=timeout)
        except FetchError:
            raise
        except TRANSIENT_ERRORS as exc:
            last = exc
            if attempt == attempts:
                break
            time.sleep(min(5 * attempt, 30))
    raise FetchError(f"download failed for {name}: {last}") from None


def _download_asset_once(document: dict, asset: dict, destination: Path, token="", timeout=120) -> dict:
    name = _validate_asset_name(asset.get("name"))
    sha256 = _validate_sha256(asset.get("sha256"), name)
    expected_size = _validate_size(asset.get("size"), name)
    destination = destination.resolve()
    final = destination / name
    part = destination / (name + ".part")
    if final.parent.resolve() != destination or part.parent.resolve() != destination:
        raise FetchError("asset escapes the download destination")
    for path in (final, part):
        if path.is_symlink():
            raise FetchError(f"symbolic-link download targets are forbidden: {path.name}")
    if final.exists():
        if not final.is_file():
            raise FetchError(f"download target is not a regular file: {final.name}")
        result = _hash_and_secret_check(final, sha256, expected_size)
        result.update({"role": asset["role"], "name": name, "path": str(final), "status": "cached"})
        return result

    url = asset_url(document, asset)
    offset = part.stat().st_size if part.exists() else 0
    if expected_size is not None and offset > expected_size:
        part.unlink()
        offset = 0
    if offset:
        _assert_no_private_data(part)
    try:
        response = _open_response(_request(url, token, offset), timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and expected_size is not None and offset == expected_size:
            result = _atomic_promote(part, final, sha256, expected_size)
            result.update({"role": asset["role"], "name": name, "path": str(final), "status": "resumed"})
            return result
        if exc.code not in (401, 403, 404) or not token or asset.get("url") is not None:
            raise FetchError(f"download failed for {name}: HTTP {exc.code}") from None
        # A private repository answers the browser download path with 404; the REST asset endpoint works with the token.
        api_url = _api_asset_url(document, asset, token, timeout)
        if not api_url:
            raise FetchError(f"download failed for {name}: HTTP {exc.code}") from None
        try:
            response = _open_response(_request(api_url, token, offset), timeout)
        except urllib.error.HTTPError as retry:
            raise FetchError(f"download failed for {name}: HTTP {retry.code}") from None
        except urllib.error.URLError as retry:
            reason = getattr(retry, "reason", "network error")
            raise FetchError(f"download failed for {name}: {reason}") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", "network error")
        raise FetchError(f"download failed for {name}: {reason}") from None

    with response:
        status = getattr(response, "status", None) or response.getcode() or 200
        append = status == 206 and offset > 0
        if append:
            content_range = response.headers.get("Content-Range", "")
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", content_range)
            if not match or int(match.group(1)) != offset:
                raise FetchError(f"invalid Content-Range while resuming {name}")
            if expected_size is not None and match.group(3) != "*":
                if int(match.group(3)) != expected_size:
                    raise FetchError(f"total size changed while resuming {name}")
        else:
            offset = 0
        mode = "ab" if append else "wb"
        digest_size = offset
        try:
            with part.open(mode) as handle:
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    digest_size += len(chunk)
                    if expected_size is not None and digest_size > expected_size:
                        raise FetchError(f"download exceeds declared size for {name}")
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception as exc:
            # Keep a partial body so the retry can resume; only a proven oversize is discarded.
            if isinstance(exc, FetchError):
                try:
                    part.unlink()
                except FileNotFoundError:
                    pass
            raise

    try:
        result = _atomic_promote(part, final, sha256, expected_size)
    except FetchError:
        try:
            part.unlink()
        except FileNotFoundError:
            pass
        raise
    result.update({
        "role": asset["role"],
        "name": name,
        "path": str(final),
        "status": "resumed" if append else "downloaded",
    })
    return result


def fetch_selected(manifest_path: Path, destination: Path, only=None, timeout=120) -> list:
    document = load_manifest(manifest_path)
    selectors = set()
    for group in only or []:
        selectors.update(item for item in group.split(",") if item)
    assets = [
        asset
        for asset in document["assets"]
        if not (
            asset.get("required") is False
            and asset.get("sha256") is None
            and asset.get("url") is None
        )
    ]
    if selectors:
        assets = [asset for asset in assets if asset["role"] in selectors or asset["name"] in selectors]
        matched = {item for asset in assets for item in (asset["role"], asset["name"])}
        missing = selectors - matched
        if missing:
            raise FetchError(f"--only matched no asset: {', '.join(sorted(missing))}")
    if not assets:
        raise FetchError("no assets selected")
    destination.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    results = []
    for asset in assets:
        result = download_asset(document, asset, destination, token=token, timeout=timeout)
        if "image_id" in asset:
            result["image_id"] = asset["image_id"]
        results.append(result)
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    parser.add_argument("--dest", type=Path, default=Path("downloads"))
    parser.add_argument("--only", action="append", help="asset role/name; repeat or comma-separate")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--json", action="store_true", help="print a machine-readable receipt")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        results = fetch_selected(args.manifest, args.dest, args.only, args.timeout)
    except (FetchError, OSError) as exc:
        print(f"fetch: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"schema_version": 1, "assets": results}, indent=2))
    else:
        for result in results:
            print(f"{result['status']}: {result['role']} {result['name']} sha256={result['sha256']} size={result['size']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
