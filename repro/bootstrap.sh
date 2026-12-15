#!/usr/bin/env bash
# Rebuild a clean ARM64 G98 from locked Release assets. Never reboot or erase old phone data.
set -Eeuo pipefail
umask 077
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$BASH_SOURCE")" && pwd)
MANIFEST="$SCRIPT_DIR/manifest.json"
DESTROOT=""
SKIP_KERNEL=0
NO_PROVISION=0
STAGE=startup
usage() {
  cat <<'EOF'
Usage: bootstrap.sh [--manifest FILE] [--destdir DIR] [--skip-kernel] [--provision|--no-provision]

--destdir is a rehearsal root: no host apt, depmod, systemctl, Docker or reboot.
A real kernel install exits 75 if a manual reboot is needed; rerun the same command afterwards.
EOF
}
while (($#)); do
  case "$1" in
    --manifest) (($# >= 2)) || { echo "--manifest needs a file" >&2; exit 2; }; MANIFEST=$2; shift 2 ;;
    --destdir) (($# >= 2)) || { echo "--destdir needs a directory" >&2; exit 2; }; DESTROOT=$2; shift 2 ;;
    --skip-kernel) SKIP_KERNEL=1; shift ;;
    --provision) NO_PROVISION=0; shift ;;
    --no-provision) NO_PROVISION=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "bootstrap: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done
[[ -f "$MANIFEST" ]] || { echo "bootstrap: manifest not found: $MANIFEST" >&2; exit 1; }
[[ -f "$SCRIPT_DIR/fetch.py" && -f "$SCRIPT_DIR/verify.sh" ]] || { echo "bootstrap: repro helpers are incomplete" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "bootstrap: python3 is required" >&2; exit 1; }
if [[ -n "$DESTROOT" ]]; then
  [[ "$DESTROOT" != "/" ]] || { echo "bootstrap: --destdir cannot be /" >&2; exit 2; }
  mkdir -p -- "$DESTROOT"
  DESTROOT=$(CDPATH= cd -- "$DESTROOT" && pwd -P)
fi
if [[ -n "$DESTROOT" ]]; then STATE_ROOT="$DESTROOT/var/lib/g98-repro"; else STATE_ROOT=/var/lib/g98-repro; fi
ASSET_DIR="$STATE_ROOT/assets"
RECEIPT="$STATE_ROOT/download-receipt.json"
KERNEL_RECORD="$STATE_ROOT/kernel.json"
RUNTIME_RECORD="$STATE_ROOT/runtime.json"
IMAGE_RECORD="$STATE_ROOT/image.json"
PROVISION_RECORD="$STATE_ROOT/provision.json"
OWNER_RECORD="$STATE_ROOT/install-owner.json"
RESUMING=0
die() { printf 'bootstrap: %s\n' "$*" >&2; exit 1; }
stage() { STAGE=$1; printf '\n[bootstrap:%s]\n' "$STAGE"; }

archive_extract() {
  local mode=$1 archive=$2 output=$3
  python3 - "$mode" "$archive" "$output" <<'PY'
import hashlib, os, posixpath, re, subprocess, sys, tarfile
from pathlib import Path
mode, archive, output_name = sys.argv[1:4]
output = Path(output_name)
APEX = ["com.android.tzdata", "com.android.adservices", "com.android.appsearch", "com.android.extservices", "com.android.ipsec", "com.android.media.swcodec", "com.android.mediaprovider", "com.android.neuralnetworks", "com.android.ondevicepersonalization", "com.android.os.statsd", "com.android.scheduling", "com.android.sdkext", "com.android.uwb"]
HAL = ["android.hardware.thermal@2.0-service.mock", "lar_patch2.so", "lmkd.real", "sensors-hal.dex", "sensors_trace.bin.gz"]
PRIVATE = re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----\r?\n(?:[A-Za-z][A-Za-z0-9-]*:[^\r\n]*\r?\n)*[A-Za-z0-9+/]{20,}")
DENIED = {".ssh", ".git", ".persona-secret", ".env", "wx-identities.conf", "cloudphone.token", "console.key", "g98-tls.key", "id_rsa", "id_ed25519", "g98-sensors-seed.txt", "g98-wifi.prop", "modem.prop", "persona.json", "auth_hold", "_auth_key", "mmkv", "shared_prefs", "micromsg"}
def fail(message): raise SystemExit(f"bootstrap: {mode} archive rejected: {message}")
def normalized(name):
    if not name or "\\" in name or name.startswith(("/", "\\")) or any(ord(c) < 32 for c in name): fail("unsafe member name")
    path = posixpath.normpath(name)
    if path == ".": return path
    parts = path.split("/")
    if path.startswith("/") or any(part in ("", ".", "..") for part in parts): fail(f"path traversal: {name}")
    lowered = [part.lower() for part in parts]
    if any(part in DENIED or part.endswith((".pem", ".p12", ".pfx", ".jks", ".keystore")) for part in lowered): fail(f"private material name: {path}")
    return path
if output.exists() or output.is_symlink(): fail(f"output already exists: {output}")
output.parent.mkdir(parents=True, exist_ok=True)
output.mkdir()
files, directories, links = {}, {"."}, []
process = None
try:
    if archive.endswith(".zst"):
        command = ["zstd"]
        if os.name == "nt":  # zstd ships as a Bash tool only, never a native Windows binary
            command = [os.environ.get("G98_REPRO_BASH", "bash"), "-c", 'exec zstd "$@"', "zstd"]
        process = subprocess.Popen(command + ["-dc", "--", archive], stdout=subprocess.PIPE)
        stream = tarfile.open(fileobj=process.stdout, mode="r|")
    else:
        stream = tarfile.open(archive, mode="r|*")
    with stream:
        for member in stream:
            path = normalized(member.name)
            if path == ".":
                if not member.isdir(): fail("root member is not a directory")
                continue
            if member.isdir():
                if path in files or path in {item[0] for item in links}: fail(f"file/directory conflict: {path}")
                directories.add(path)
                (output / path).mkdir(parents=True, exist_ok=True)
                continue
            if member.issym():
                if mode not in ("kernel", "runtime"): fail("links are forbidden in template/apps")
                if path in files or path in directories: fail(f"duplicate member: {path}")
                target = member.linkname
                if not target or target.startswith(("/", "\\")) or "\\" in target or any(ord(c) < 32 for c in target): fail("unsafe symlink target")
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
                if resolved == ".." or resolved.startswith("../") or resolved.startswith("/"): fail("escaping symlink target")
                links.append((path, target))
                continue
            if not member.isfile(): fail(f"links/special files are not regular payloads: {path}")
            if path in files or path in directories: fail(f"duplicate member: {path}")
            destination = output / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = stream.extractfile(member)
            if source is None: fail(f"cannot read member: {path}")
            digest = hashlib.sha256()
            tail = b""
            temporary = destination.with_name(destination.name + ".tmp")
            try:
                with source, temporary.open("xb") as target_file:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk: break
                        if PRIVATE.search(tail + chunk): fail(f"private key payload: {path}")
                        digest.update(chunk)
                        target_file.write(chunk)
                        tail = (tail + chunk)[-128:]
                    target_file.flush(); os.fsync(target_file.fileno())
                os.chmod(temporary, member.mode & 0o777)
                os.replace(temporary, destination)
            finally:
                if temporary.exists(): temporary.unlink()
            files[path] = digest.hexdigest()
    if process is not None and process.wait() != 0: fail("zstd decompression failed")
finally:
    if process is not None and process.poll() is None: process.kill(); process.wait()
for path, target in links:
    destination = output / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, destination)
sums_path = output / "SHA256SUMS"
if "SHA256SUMS" not in files: fail("missing root SHA256SUMS")
sums = {}
for line in sums_path.read_text(encoding="utf-8").splitlines():
    match = re.fullmatch(r"([0-9a-f]{64}) ([ *])(.+)", line)
    if not match: fail("malformed SHA256SUMS line")
    path = normalized(match.group(3))
    if path in (".", "SHA256SUMS") or path in sums: fail("self-reference or duplicate in SHA256SUMS")
    sums[path] = match.group(1)
if set(sums) != set(files) - {"SHA256SUMS"}: fail("SHA256SUMS must cover every regular file except itself")
for path, expected in sums.items():
    if files[path] != expected: fail(f"internal SHA-256 mismatch: {path}")
if mode in ("kernel", "runtime") and "FILES.manifest" not in files: fail("missing FILES.manifest")
if mode == "apps":
    expected = {"SHA256SUMS", "wechat879.apk", "workphone-agent.apk", "workphone-probe.apk"}
    if set(files) != expected: fail("apps must contain exactly SHA256SUMS and three APKs")
if mode == "runtime":
    start = output / "srv/redroid/wx-start.sh"
    if not start.is_file() or start.is_symlink(): fail("runtime must contain srv/redroid/wx-start.sh")
    os.chmod(start, 0o755)
    required = {
        "etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf",
        "etc/modules-load.d/g98-egress.conf", "etc/modules-load.d/g98-iptables.conf", "etc/modules-load.d/g98_battery.conf",
        "etc/sysctl.d/99-g98-memory.conf", "etc/sysctl.d/99-g98-coredump.conf",
    }
    missing = sorted(name for name in required if name not in files)
    if missing: fail(f"runtime host initialization files are missing: {missing}")
    forbidden = {"root/webconsole/env", "root/webconsole/boards.json", "root/webconsole/cert.pem", "root/webconsole/key.pem"}
    if forbidden.intersection(files): fail("golden webconsole env/boards/cert/key is forbidden")
if mode == "kernel":
    required = {"source/g98-linux.diff", "source/.config", "source/source-commit", "FILES.manifest", "SHA256SUMS"}
    if not required.issubset(files): fail("kernel source metadata is incomplete")
    modules = output / "lib/modules"
    releases = [p.name for p in modules.iterdir() if p.is_dir() and not p.is_symlink()] if modules.is_dir() else []
    if len(releases) != 1 or not re.fullmatch(r"[A-Za-z0-9._+~-]+", releases[0]): fail("exactly one safe lib/modules/KREL directory is required")
    boot_files = [Path(path).name for path in files if path.startswith("boot/")]
    for alternatives in (("vmlinuz", "Image"), ("uInitrd", "initrd.img"), ("System.map",), ("config",)):
        if not any(name.startswith(alternatives) for name in boot_files): fail(f"missing boot artifact: {alternatives}")
    dtb_payloads = [path for path in files if path.startswith("boot/dtb/") or path.endswith((".dtb", ".dtbo"))]
    if not dtb_payloads: fail("missing boot DTB payload")
if mode == "template":
    base = {"SHA256SUMS", "rootfs.ext4", "boot-data/pivot-init", "boot-data/image_locked", "boot-data/image_locked.properties", "boot-data/rootfs.properties", "boot-data/verification.txt", "boot-data/local/apeximg/images.list", "boot-data/local/tmp/futexwake", "boot-data/local/tmp/g98_sensors_trace.bin", "boot-data/local/tmp/inputd.jar"}
    base.update(f"boot-data/local/hal/{name}" for name in HAL)
    base.update(f"boot-data/local/apeximg/{name}.img" for name in APEX)
    if set(files) != base: fail(f"template file whitelist mismatch: {sorted(set(files) ^ base)}")
    if (output / "boot-data/image_locked").stat().st_size != 0: fail("image_locked must be empty")
    if (output / "boot-data/image_locked.properties").read_text(encoding="utf-8") != "target=/srv/redroid/wx5.image_locked\nsize=0\n": fail("image_locked.properties mismatch")
    properties = {}
    for line in (output / "boot-data/rootfs.properties").read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator: properties[key] = value
    if properties.get("source_path") != "/srv/rootfs/wx5/rootfs.ext4": fail("rootfs.properties source path")
    if properties.get("raw_size_bytes") != str((output / "rootfs.ext4").stat().st_size): fail("rootfs raw size mismatch")
    if properties.get("source_sha256") != files.get("rootfs.ext4"): fail("rootfs source hash mismatch")
    lines = (output / "boot-data/local/apeximg/images.list").read_text(encoding="utf-8").splitlines()
    if len(lines) != 13: fail("images.list must contain exactly 13 lines")
    seen = []
    for line in lines:
        fields = line.split()
        if len(fields) != 3 or not re.fullmatch(r"[0-9a-f]{64}", fields[2]): fail("images.list requires: name blocks sha256")
        name, blocks_text, expected = fields
        if not blocks_text.isdigit() or int(blocks_text) <= 0: fail(f"invalid block count for {name}")
        seen.append(name)
        relative = f"boot-data/local/apeximg/{name}.img"
        image = output / relative
        if image.stat().st_size != int(blocks_text) * 4096: fail(f"image size/block count mismatch for {name}")
        if files.get(relative) != expected: fail(f"images.list SHA-256 mismatch for {name}")
    if seen != APEX: fail("images.list names/order do not match the locked 13 APEX set")
    empty = output / "boot-data/local/tmp/.sysmeta/empty_hwsim"
    if not empty.is_dir() or empty.is_symlink() or any(empty.iterdir()): fail("empty_hwsim must be an empty real directory")
    for executable in ["boot-data/pivot-init", "boot-data/local/tmp/futexwake", "boot-data/local/hal/android.hardware.thermal@2.0-service.mock", "boot-data/local/hal/lmkd.real"]: os.chmod(output / executable, 0o755)
print(f"validated {mode} archive: {len(files) - 1} checksummed files, {len(links)} safe symlinks")
PY
}

copy_payload_tree() {
  python3 - "$1" "$2" <<'PY'
import os, posixpath, shutil, stat, sys, tempfile
from pathlib import Path
source, destination = Path(sys.argv[1]), Path(sys.argv[2])
def fail(message): raise SystemExit(f"bootstrap: payload copy refused: {message}")
def copy_entry(src, dst):
    info = src.lstat()
    if stat.S_ISLNK(info.st_mode):
        target = os.readlink(src)
        if target.startswith(("/", "\\")) or "\\" in target: fail(f"absolute link: {src}")
        rel = src.relative_to(source).as_posix()
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
        if resolved == ".." or resolved.startswith("../"): fail(f"escaping link: {rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".g98-repro-link-", dir=dst.parent)
        os.close(fd); os.unlink(temporary)
        try:
            os.symlink(target, temporary)
            os.replace(temporary, dst)
        finally:
            if os.path.lexists(temporary): os.unlink(temporary)
    elif stat.S_ISDIR(info.st_mode):
        if dst.is_symlink(): fail(f"destination directory is a symlink: {dst}")
        dst.mkdir(parents=True, exist_ok=True)
        os.chmod(dst, stat.S_IMODE(info.st_mode))
        for child in sorted(src.iterdir(), key=lambda p: p.name): copy_entry(child, dst / child.name)
    elif stat.S_ISREG(info.st_mode):
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".g98-repro-file-", dir=dst.parent)
        try:
            with os.fdopen(fd, "wb") as target, src.open("rb") as origin:
                shutil.copyfileobj(origin, target, 1024 * 1024)
                target.flush(); os.fsync(target.fileno())
            os.chmod(temporary, stat.S_IMODE(info.st_mode))
            os.replace(temporary, dst)
        finally:
            if os.path.exists(temporary): os.unlink(temporary)
    else: fail(f"special file: {src}")
copy_entry(source, destination)
PY
}
asset_for_role() {
  python3 - "$RECEIPT" "$1" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle: receipt = json.load(handle)
for asset in receipt["assets"]:
    if asset["role"] == sys.argv[2]: print(asset["path"]); break
else: raise SystemExit(f"asset role missing from receipt: {sys.argv[2]}")
PY
}
write_json() {
  python3 - "$1" "$2" <<'PY'
import json, os, sys
path, payload = sys.argv[1], json.loads(sys.argv[2])
temporary = path + ".tmp"
with open(temporary, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, indent=2, sort_keys=True); handle.write("\n")
os.replace(temporary, path)
PY
}
assert_new_install() {
  RESUMING=0
  [[ ! -f "$OWNER_RECORD" ]] || RESUMING=1
  mkdir -p -- "$STATE_ROOT"
  python3 - "$DESTROOT" "$MANIFEST" "$OWNER_RECORD" "$PROVISION_RECORD" "$RESUMING" <<'PY'
from pathlib import Path
import hashlib, json, os, secrets, sys
root = Path(sys.argv[1] or "/")
state = root / "var/lib/g98-repro"
owner_path, provision_path = Path(sys.argv[3]), Path(sys.argv[4])
resuming = sys.argv[5] == "1"
def fail(message): raise SystemExit(f"bootstrap: install ownership refused: {message}")
def load(path):
    try:
        with path.open(encoding="utf-8") as handle: return json.load(handle)
    except (OSError, ValueError) as exc: fail(f"cannot read {path.name}: {exc}")
def atomic(path, payload):
    temporary = str(path) + ".tmp"
    with open(temporary, "x", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True); handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
    os.replace(temporary, path)
digest = hashlib.sha256()
with open(sys.argv[2], "rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""): digest.update(chunk)
manifest_hash = digest.hexdigest()
existing = []
for index in range(1, 6):
    for prefix in ("srv/vmdata", "srv/rootfs", "srv/redroid"):
        path = root / prefix / f"wx{index}"
        if path.is_symlink(): existing.append(str(path) + " (symlink)")
        elif path.exists() and (not path.is_dir() or any(path.iterdir())): existing.append(str(path))
    marker = root / "srv/redroid" / f"wx{index}.image_locked"
    if marker.exists() or marker.is_symlink(): existing.append(str(marker))
for relative in ("srv/redroid/wx-identities.conf", "srv/redroid/wx-start.sh", "etc/g98/cloudphone.token", "etc/g98/tls/console.key", "etc/g98/tls/console.crt", "root/webconsole/server.py", "root/webconsole/env", "root/webconsole/boards.json", "etc/systemd/system/g98-wx@.service"):
    path = root / relative
    if path.exists() or path.is_symlink(): existing.append(str(path))
if not resuming:
    state_entries = list(state.iterdir()) if state.exists() else []
    if state_entries or existing:
        for path in state_entries + existing: print(f"refusing unowned existing path: {path}", file=sys.stderr)
        fail("no install-owner.json; existing state/runtime/business data is never adopted")
    owner = {"schema_version": 1, "install_id": secrets.token_hex(16), "manifest_sha256": manifest_hash}
    atomic(owner_path, owner)
else:
    owner = load(owner_path)
    if owner.get("schema_version") != 1 or not owner.get("install_id") or owner.get("manifest_sha256") != manifest_hash:
        fail("manifest SHA-256/schema differs from install-owner.json; use a new clean target")
    if provision_path.exists():
        provision = load(provision_path)
        if provision.get("owner_id") != owner["install_id"] or provision.get("manifest_sha256") != manifest_hash: fail("provision record belongs to another installation/manifest")
    elif existing:
        fail("existing runtime/wx data has no matching provision record")
if not provision_path.exists():
    atomic(provision_path, {"owner_id": owner["install_id"], "manifest_sha256": manifest_hash, "instances": []})
PY
  if [[ -z "$DESTROOT" && "$NO_PROVISION" = 0 && "$RESUMING" = 0 ]] && command -v docker >/dev/null 2>&1; then
    local running
    running=$(docker ps -a --format '{{.Names}}' 2>/dev/null || true)
    if grep -Exq 'wx[1-5]' <<<"$running"; then die "unowned wx1..wx5 containers already exist"; fi
  fi
}
ensure_packages() {
  [[ -z "$DESTROOT" ]] || return 0
  (($#)) || return 0
  export DEBIAN_FRONTEND=noninteractive
  # A fresh board may sit behind a flaky resolver or mirror; retry instead of dying mid-install.
  local attempt extra=""
  for attempt in 1 2 3 4; do
    [[ -z "$extra" ]] || echo "bootstrap: apt retry $attempt as root over IPv4" >&2
    if apt-get $extra update && apt-get $extra install -y --no-install-recommends "$@"; then
      return 0
    fi
    echo "bootstrap: apt attempt $attempt failed; retrying" >&2
    # A fresh board behind a flaky resolver fails to resolve as the _apt sandbox user; force IPv4 as root.
    extra="-o Acquire::Retries=5 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 -o Acquire::ForceIPv4=true -o APT::Sandbox::User=root"
    sleep $((attempt * 10))
  done
  die "apt-get could not install: $*"
}
preflight() {
  stage preflight
  if [[ -n "$DESTROOT" ]]; then
    echo "destdir rehearsal: host architecture, disk/RAM, apt, depmod, systemd and Docker are not used"
  else
    [[ $(id -u) = 0 ]] || die "real installation must run as root"
    case $(uname -m) in aarch64|arm64) ;; *) die "real installation requires ARM64" ;; esac
    [[ -r /etc/os-release ]] || die "missing /etc/os-release"
    . /etc/os-release
    ID=${ID:-}
    ID_LIKE=${ID_LIKE:-}
    [[ $ID =~ ^(debian|ubuntu|armbian)$ || $ID_LIKE =~ debian ]] || die "Debian/Ubuntu/Armbian is required"
    command -v apt-get >/dev/null 2>&1 || die "apt-get is required"
    python3 - <<'PY'
# G98_REPRO_REAL_RESOURCE_CHECK
import os, sys
from pathlib import Path

GIB = 1024 ** 3
MIN_FREE_GIB = 45
MIN_MEMORY_GIB = 12

def parse_memtotal_kib(text):
    lines = [line for line in text.splitlines() if line.startswith("MemTotal:")]
    if len(lines) != 1: raise ValueError("/proc/meminfo must contain exactly one MemTotal line")
    fields = lines[0].split()
    if len(fields) != 3 or fields[0] != "MemTotal:" or fields[2] != "kB" or not fields[1].isascii() or not fields[1].isdigit():
        raise ValueError("invalid MemTotal; expected 'MemTotal: INTEGER kB'")
    return int(fields[1])

def check_resources(available_bytes, meminfo_text):
    memory_bytes = parse_memtotal_kib(meminfo_text) * 1024
    if available_bytes < MIN_FREE_GIB * GIB:
        raise SystemExit(f"bootstrap: real preflight: / has {available_bytes / GIB:.2f} GiB available; at least {MIN_FREE_GIB} GiB free is required")
    if memory_bytes < MIN_MEMORY_GIB * GIB:
        raise SystemExit(f"bootstrap: real preflight: MemTotal is {memory_bytes / GIB:.2f} GiB; at least {MIN_MEMORY_GIB} GiB RAM is required")
    return memory_bytes

def main():
    try:
        status = os.statvfs("/")
        available = status.f_bavail * status.f_frsize
        meminfo = Path("/proc/meminfo").read_text(encoding="ascii")
        memory = check_resources(available, meminfo)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"bootstrap: real preflight cannot determine disk/RAM: {exc}")
    print(f"real preflight: / available={available / GIB:.1f} GiB (minimum {MIN_FREE_GIB}), MemTotal={memory / GIB:.1f} GiB (minimum {MIN_MEMORY_GIB})")

if __name__ == "__main__": main()
PY
  fi
  assert_new_install
  mkdir -p -- "$ASSET_DIR"
}
fetch_assets() {
  stage fetch
  local -a selectors=()
  while IFS= read -r role; do selectors+=(--only "$role"); done < <(python3 - "$MANIFEST" "$SKIP_KERNEL" "$NO_PROVISION" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle: doc = json.load(handle)
required = {"android-image", "runtime"}
if sys.argv[3] == "0": required.update({"android-runtime-template", "apps"})
for asset in doc.get("assets", []):
    role = asset.get("role")
    if role == "kernel" and sys.argv[2] == "1": continue
    if role in required or (asset.get("required") is True and role not in ("apps", "android-runtime-template")): print(role)
PY
)
  ((${#selectors[@]})) || die "manifest selected no assets"
  # A pre-seeded content-addressed cache lets a board on a slow link skip gigabytes of downloads;
  # fetch.py still verifies every hash, so only recorded assets survive the seeding.
  if [[ -n "${G98_REPRO_ASSET_CACHE:-}" && -d "${G98_REPRO_ASSET_CACHE}" ]]; then
    mkdir -p "$ASSET_DIR"
    for cached in "$G98_REPRO_ASSET_CACHE"/*; do
      [[ -f "$cached" ]] || continue
      [[ -e "$ASSET_DIR/${cached##*/}" ]] || cp -f -- "$cached" "$ASSET_DIR/${cached##*/}"
    done
  fi
  python3 "$SCRIPT_DIR/fetch.py" --manifest "$MANIFEST" --dest "$ASSET_DIR" "${selectors[@]}" --json >"$STATE_ROOT/.download-receipt.tmp"
  mv -f -- "$STATE_ROOT/.download-receipt.tmp" "$RECEIPT"
}
kernel_release() {
  python3 - "$1" <<'PY'
import sys
from pathlib import Path
path = Path(sys.argv[1]) / "lib/modules"
releases = [p.name for p in path.iterdir() if p.is_dir() and not p.is_symlink()]
if len(releases) != 1: raise SystemExit("cannot determine KREL")
print(releases[0])
PY
}
install_kernel() {
  stage install-kernel
  if [[ "$SKIP_KERNEL" = 1 ]]; then echo "skipped by --skip-kernel"; return; fi
  local archive unpacked krel current
  archive=$(asset_for_role kernel)
  unpacked=$(mktemp -d "$STATE_ROOT/kernel.XXXXXX"); rmdir "$unpacked"
  archive_extract kernel "$archive" "$unpacked"
  krel=$(kernel_release "$unpacked")
  copy_payload_tree "$unpacked/boot" "$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1] or "/") / "boot")' "$DESTROOT")"
  copy_payload_tree "$unpacked/lib/modules" "$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1] or "/") / "lib/modules")' "$DESTROOT")"
  python3 - "$unpacked" "$KERNEL_RECORD" "$krel" "${DESTROOT:+1}" <<'PY'
import json, os, sys
from pathlib import Path
source, record, krel = sys.argv[1:4]
payload = {"release": krel, "source_commit": (Path(source) / "source/source-commit").read_text("ascii").strip(), "staged": bool(sys.argv[4]), "layout": "raw boot + lib/modules", "depmod_required": bool(sys.argv[4])}
temporary = record + ".tmp"
with open(temporary, "w", encoding="utf-8") as handle: json.dump(payload, handle, indent=2); handle.write("\n")
os.replace(temporary, record)
PY
  if [[ -n "$DESTROOT" ]]; then echo "staged raw /boot and /lib/modules/$krel; depmod was not run"; return; fi
  command -v depmod >/dev/null 2>&1 || ensure_packages kmod
  depmod -a "$krel"
  current=$(uname -r)
  if [[ "$current" != "$krel" ]]; then
    write_json "$STATE_ROOT/reboot-required.json" "{\"installed_release\":\"$krel\",\"running_release\":\"$current\",\"rerun\":\"same bootstrap command after a manual reboot\"}"
    printf '\nKERNEL ACTIVATION REQUIRED\nInstalled: %s\nRunning:  %s\nNo Android data or containers were provisioned.\nRestart the board at your convenience, then rerun this exact command.\n' "$krel" "$current" >&2
    exit 75
  fi
  write_json "$STATE_ROOT/reboot-required.json" "{\"installed_release\":\"$krel\",\"running_release\":\"$current\",\"active\":true}"
}
runtime_units() {
  python3 - "$1" "$NO_PROVISION" <<'PY'
import sys
from pathlib import Path
root = Path(sys.argv[1]) / "etc/systemd/system"
required = [] if sys.argv[2] == "1" else ["g98-api.service", "g98-battery-sim.service", "g98-camd.service", "g98-camidle.service", "g98-dashboard.service", "g98-mediamtx.service", "g98-netup.service", "g98-selinux-policy.service", "g98-thermald.service", "g98-wifi-ap.service", "g98-zram.service", "g98-memlimit.timer", "g98-trim.timer", "g98-wx@.service"]
for name in required:
    if not (root / name).is_file(): raise SystemExit(f"runtime missing required unit: {name}")
candidates = ["g98-zram.service", "g98-selinux-policy.service", "g98-thermald.service", "g98-battery-sim.service", "g98-wifi-ap.service", "g98-netup.service", "g98-mediamtx.service", "g98-camd.service", "g98-camidle.service", "g98-dashboard.service", "g98-api.service", "g98-webconsole.service", "g98-memlimit.timer", "g98-trim.timer"]
for name in candidates:
    if (root / name).is_file(): print(name)
PY
}
reload_kernel_modules() {
  # systemd ships this helper outside PATH on Debian and Ubuntu images; a bare
  # call would abort the whole bootstrap under "set -e".
  if command -v systemd-modules-load >/dev/null 2>&1; then
    systemd-modules-load
  elif [[ -x /usr/lib/systemd/systemd-modules-load ]]; then
    /usr/lib/systemd/systemd-modules-load
  elif [[ -x /lib/systemd/systemd-modules-load ]]; then
    /lib/systemd/systemd-modules-load
  else
    echo "bootstrap: systemd-modules-load unavailable; module autoload left to systemd"
  fi
}

install_runtime() {
  stage install-runtime
  local archive unpacked unit directory
  local -a units=()
  archive=$(asset_for_role runtime)
  unpacked=$(mktemp -d "$STATE_ROOT/runtime.XXXXXX"); rmdir "$unpacked"
  archive_extract runtime "$archive" "$unpacked"
  for directory in root etc usr srv; do
    [[ ! -e "$unpacked/$directory" ]] || copy_payload_tree "$unpacked/$directory" "$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1] or "/") / sys.argv[2])' "$DESTROOT" "$directory")"
  done
  mapfile -t units < <(runtime_units "$unpacked")
  if [[ "$NO_PROVISION" = 0 ]]; then generate_local_material; else generate_webconsole_config; fi
  if [[ -z "$DESTROOT" ]]; then
    ensure_packages docker.io openssl hostapd dnsmasq iw iptables iproute2 iputils-ping ca-certificates curl kmod util-linux e2fsprogs python3 procps
    reload_kernel_modules
    sysctl --system
    if systemctl is-active --quiet NetworkManager.service; then
      # The unmanaged-wlan drop-in only matters where NM owns the radio; a refused reload must not abort the rebuild.
      systemctl reload NetworkManager.service || echo "bootstrap: NetworkManager reload failed; continuing" >&2
    fi
    systemctl daemon-reload
    systemctl enable docker.service
    systemctl is-active --quiet docker.service || systemctl start docker.service
    for unit in "${units[@]}"; do
      systemctl enable "$unit"
    done
    # The host Wi-Fi stack creates a per-instance g98-wifi.prop under /srv/vmdata as soon as it runs,
    # and provisioning reads that tree as unrecorded instance data. Hold it back until wx1..5 exist.
    systemctl stop g98-wifi-ap.service g98-netup.service 2>/dev/null || true
    if [[ "$NO_PROVISION" = 0 ]]; then
      for unit in "${units[@]}"; do
        case "$unit" in g98-wifi-ap.service | g98-netup.service) continue ;; esac
        systemctl is-active --quiet "$unit" || systemctl start "$unit"
      done
    fi
  fi
  python3 - "$RUNTIME_RECORD" "${DESTROOT:+1}" "${units[@]}" <<'PY'
import json, os, sys
record = sys.argv[1]
payload = {"staged": bool(sys.argv[2]), "enabled_units": sys.argv[3:], "daemon_reload": not bool(sys.argv[2]), "host_runtime_initialized": not bool(sys.argv[2])}
temporary = record + ".tmp"
with open(temporary, "w", encoding="utf-8") as handle: json.dump(payload, handle, indent=2); handle.write("\n")
os.replace(temporary, record)
PY
  ((${#units[@]})) || echo "no optional baseline g98 units present"
}
load_image() {
  stage load-image
  local archive actual payload
  archive=$(asset_for_role android-image)
  if [[ -n "$DESTROOT" ]]; then
    payload=$(python3 - "$MANIFEST" "$archive" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle: doc = json.load(handle)
asset = next(a for a in doc["assets"] if a["role"] == "android-image")
print(json.dumps({"staged": True, "image_id": doc["android"]["image_id"], "image_ref": doc["android"]["image_ref"], "asset_sha256": asset["sha256"], "host_docker_used": False}))
PY
)
  else
    command -v docker >/dev/null 2>&1 || die "Docker is unavailable after runtime installation"
    docker load --input "$archive"
    actual=$(docker image inspect --format '{{.Id}}' "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["android"]["image_ref"])' "$MANIFEST")")
    payload=$(python3 - "$MANIFEST" "$actual" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle: doc = json.load(handle)
if sys.argv[2] != doc["android"]["image_id"]: raise SystemExit(f"loaded image id {sys.argv[2]} != {doc['android']['image_id']}")
asset = next(a for a in doc["assets"] if a["role"] == "android-image")
print(json.dumps({"staged": False, "image_id": sys.argv[2], "image_ref": doc["android"]["image_ref"], "asset_sha256": asset["sha256"], "host_docker_used": True}))
PY
)
  fi
  write_json "$IMAGE_RECORD" "$payload"
}
generate_webconsole_config() {
  python3 - "$DESTROOT" <<'PY'
import json, os, secrets, sys
from pathlib import Path
root = Path(sys.argv[1] or "/")
web = root / "root/webconsole"
if not (web / "server.py").is_file(): raise SystemExit(0)
def atomic(path, text, mode=0o600):
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("x", encoding="utf-8") as handle: handle.write(text); handle.flush(); os.fsync(handle.fileno())
    os.chmod(temporary, mode); os.replace(temporary, path)
boards = web / "boards.json"
env = web / "env"
if boards.exists() or env.exists():
    if boards.is_symlink() or env.is_symlink() or not boards.is_file() or not env.is_file() or not boards.stat().st_size or not env.stat().st_size: raise SystemExit("partial/unsafe webconsole env/boards.json")
    raise SystemExit(0)  # Matching owner was checked by preflight; preserve target-local identity.
atomic(boards, json.dumps({"boards": [{"id": "g98-local", "name": "G98 local", "url": "http://127.0.0.1:8099", "local": True}]}, indent=2) + "\n")
devices = [{"id": f"wx{index}", "name": f"wx{index}", "backend": "docker", "container": f"wx{index}", "config": {"cpu": 4, "memory_mb": 3072, "backend": "container", "camera": f"/dev/video{10 + 2 * (index - 1)}"}} for index in range(1, 6)]
board_id = "g98-" + secrets.token_hex(6)
atomic(env, f"G98_BOARD_ID={board_id}\nG98_DEVICES={json.dumps(devices, separators=(',', ':'))}\n")
PY
}
generate_local_material() {
  python3 - "$DESTROOT" <<'PY'
import os, re, secrets, sys
from pathlib import Path
root = Path(sys.argv[1] or "/")
def atomic_text(path, value, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("x", encoding="ascii") as handle: handle.write(value); handle.flush(); os.fsync(handle.fileno())
    os.chmod(temporary, mode); os.replace(temporary, path)
token_path = root / "etc/g98/cloudphone.token"
identity_path = root / "srv/redroid/wx-identities.conf"
if token_path.exists():
    if token_path.is_symlink() or not re.fullmatch(r"[0-9a-f]{64}\n?", token_path.read_text("ascii")): raise SystemExit("invalid existing console token")
else: atomic_text(token_path, secrets.token_hex(32) + "\n", 0o600)
if identity_path.exists():
    if identity_path.is_symlink() or len(identity_path.read_text("ascii").splitlines()) != 5: raise SystemExit("invalid existing initial identity config")
else:
    lines = []
    for index in range(1, 6):
        serial = "G98" + secrets.token_hex(7).upper()
        mac = "02:" + ":".join(secrets.token_hex(1).upper() for _ in range(5))
        android_id = secrets.token_hex(8)
        lines.append(f"wx{index} {serial} {mac} - {android_id}")
    atomic_text(identity_path, "\n".join(lines) + "\n", 0o600)
PY
  local tls_dir
  tls_dir=$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1] or "/") / "etc/g98/tls")' "$DESTROOT")
  mkdir -p -- "$tls_dir"
  if [[ -e "$tls_dir/console.key" || -e "$tls_dir/console.crt" ]]; then
    [[ -f "$tls_dir/console.key" && -f "$tls_dir/console.crt" && -s "$tls_dir/console.key" && -s "$tls_dir/console.crt" ]] || die "partial console TLS material"
  else
    openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=g98-console.local" -keyout "$tls_dir/console.key" -out "$tls_dir/console.crt" >/dev/null 2>&1
  fi
  chmod 0600 "$tls_dir/console.key"
  chmod 0644 "$tls_dir/console.crt"
  generate_webconsole_config
}
copy_template_instances() {
  python3 - "$1" "$DESTROOT" "$PROVISION_RECORD" "$OWNER_RECORD" "$MANIFEST" <<'PY'
import hashlib, json, os, secrets, shutil, stat, sys
from pathlib import Path
source, root, record = Path(sys.argv[1]), Path(sys.argv[2] or "/"), sys.argv[3]
with open(sys.argv[4], encoding="utf-8") as handle: owner = json.load(handle)
manifest_digest = hashlib.sha256()
with open(sys.argv[5], "rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""): manifest_digest.update(chunk)
with open(record, encoding="utf-8") as handle: prior_payload = json.load(handle)
if prior_payload.get("owner_id") != owner["install_id"] or prior_payload.get("manifest_sha256") != manifest_digest.hexdigest(): raise SystemExit("bootstrap: provision owner/manifest mismatch")
previous_instances = {item["name"]: item for item in prior_payload.get("instances", [])}
def fail(message): raise SystemExit(f"bootstrap: template install refused: {message}")
def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""): digest.update(chunk)
    return digest.hexdigest()
def copy_entry(src, dst):
    info = src.lstat()
    if stat.S_ISLNK(info.st_mode): fail(f"template link forbidden: {src}")
    if stat.S_ISDIR(info.st_mode):
        if dst.is_symlink(): fail(f"destination is a link: {dst}")
        dst.mkdir(parents=True, exist_ok=True)
        for child in sorted(src.iterdir(), key=lambda p: p.name): copy_entry(child, dst / child.name)
    elif stat.S_ISREG(info.st_mode):
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() or dst.is_symlink(): fail(f"destination exists: {dst}")
        with src.open("rb") as origin, dst.open("xb") as target: shutil.copyfileobj(origin, target, 1024 * 1024)
        os.chmod(dst, stat.S_IMODE(info.st_mode))
    else: fail(f"special template file: {src}")
records, seeds = [], set()
staged = bool(sys.argv[2])
for index in range(1, 6):
    name = f"wx{index}"
    root_dir = root / "srv/rootfs" / name
    data_dir = root / "srv/vmdata" / name
    marker = root / "srv/redroid" / f"{name}.image_locked"
    previous = previous_instances.get(name)
    occupied = root_dir.is_symlink() or data_dir.is_symlink() or marker.is_symlink() or (root_dir.exists() and any(root_dir.iterdir())) or (data_dir.exists() and any(data_dir.iterdir())) or marker.exists()
    if previous is not None and not occupied: fail(f"recorded instance data is missing: {name}")
    if occupied:
        if previous is None: fail(f"unrecorded instance data: {name}")
        target_image = root_dir / "rootfs.ext4"
        if target_image.is_symlink() or not target_image.is_file(): fail(f"invalid resumed rootfs: {name}")
        copied_hash = sha256(target_image)
        booted = bool(previous.get("rootfs_booted"))
        # Once Android has booted on the image the template hash is gone for good; only the
        # recorded size and the pre-boot hash stay authoritative for a pristine instance.
        if booted:
            if previous.get("rootfs_size") and target_image.stat().st_size != int(previous["rootfs_size"]): fail(f"resumed rootfs size mismatch: {name}")
            copied_hash = previous.get("rootfs_sha256", copied_hash)
        elif copied_hash != previous.get("rootfs_sha256") or copied_hash != sha256(source / "rootfs.ext4"): fail(f"resumed rootfs hash mismatch: {name}")
        seed_path = data_dir / "local/tmp/g98-sensors-seed.txt"
        if seed_path.is_symlink() or not seed_path.is_file(): fail(f"resumed seed missing: {name}")
        seed = seed_path.read_text("ascii").strip()
        if len(seed) != 32 or any(c not in "0123456789abcdef" for c in seed): fail(f"invalid resumed seed: {name}")
        seeds.add(seed)
        if marker.stat().st_size != 0: fail(f"resumed marker not empty: {name}")
        resumed = dict(previous)
        resumed.update({"name": name, "rootfs_sha256": copied_hash, "rootfs_size": target_image.stat().st_size, "seed_path": "local/tmp/g98-sensors-seed.txt"})
        if staged: resumed["apps_staged"] = True
        records.append(resumed)
        continue
    for path in (root_dir, data_dir):
        if path.is_symlink() or (path.exists() and any(path.iterdir())): fail(f"non-empty target: {path}")
    if marker.exists() or marker.is_symlink(): fail(f"marker exists: {marker}")
    root_dir.mkdir(parents=True, exist_ok=True)
    target_image = root_dir / "rootfs.ext4"
    temporary = root_dir / ".rootfs.ext4.tmp"
    with (source / "rootfs.ext4").open("rb") as origin, temporary.open("xb") as target:
        shutil.copyfileobj(origin, target, 4 * 1024 * 1024)
        target.flush(); os.fsync(target.fileno())
    os.chmod(temporary, 0o600)
    copied_hash = sha256(temporary)
    if copied_hash != sha256(source / "rootfs.ext4"): fail("copied rootfs hash mismatch")
    os.replace(temporary, target_image)
    data_dir.mkdir(parents=True, exist_ok=True)
    copy_entry(source / "boot-data/pivot-init", data_dir / "pivot-init")
    copy_entry(source / "boot-data/local", data_dir / "local")
    seed = secrets.token_hex(16)
    seeds.add(seed)
    seed_path = data_dir / "local/tmp/g98-sensors-seed.txt"
    with seed_path.open("x", encoding="ascii") as handle: handle.write(seed)
    os.chmod(seed_path, 0o644)
    marker.parent.mkdir(parents=True, exist_ok=True)
    with marker.open("xb"): pass
    os.chmod(marker, 0o644)
    records.append({"name": name, "rootfs_sha256": copied_hash, "rootfs_size": target_image.stat().st_size, "apps_staged": staged, "apps_installed": False, "packages_installed": [], "seed_path": "local/tmp/g98-sensors-seed.txt"})
hal_source = source / "boot-data/local/hal"
hal_target = root / "srv/redroid/hal"
if hal_source.is_dir() and not (hal_target.exists() and any(hal_target.iterdir())):
    copy_entry(hal_source, hal_target)
if len(seeds) != 5: fail("sensor seeds are not unique")
payload = {"owner_id": owner["install_id"], "manifest_sha256": manifest_digest.hexdigest(), "instances": records, "template_sha256_verified": True, "metadata_copied_to_data": False}
temporary_record = record + ".tmp"
with open(temporary_record, "w", encoding="utf-8") as handle: json.dump(payload, handle, indent=2); handle.write("\n")
os.replace(temporary_record, record)
PY
}
record_apps_installed() {
  python3 - "$PROVISION_RECORD" "$1" "$MANIFEST" <<'PY'
import json, os, sys
path, name, manifest = sys.argv[1:4]
with open(manifest, encoding="utf-8") as handle: doc = json.load(handle)
expected = [p["archive_name"] for p in doc["apps"]["packages"]]
with open(path, encoding="utf-8") as handle: payload = json.load(handle)
instance = next(item for item in payload["instances"] if item["name"] == name)
instance["packages_installed"] = expected
instance["apps_installed"] = True
temporary = path + ".tmp"
with open(temporary, "w", encoding="utf-8") as handle: json.dump(payload, handle, indent=2); handle.write("\n")
os.replace(temporary, path)
PY
}
record_rootfs_booted() {
  python3 - "$PROVISION_RECORD" "$1" <<'PY'
import json, os, sys
path, name = sys.argv[1:3]
with open(path, encoding="utf-8") as handle: payload = json.load(handle)
instance = next(item for item in payload["instances"] if item["name"] == name)
# From the first boot on, Android writes into the ext4 image, so the template hash no longer holds.
instance["rootfs_booted"] = True
temporary = path + ".tmp"
with open(temporary, "w", encoding="utf-8") as handle: json.dump(payload, handle, indent=2); handle.write("\n")
os.replace(temporary, path)
PY
}

generate_identities() {
  local name=$1 script
  # The template/archive boundary forbids per-container Wi-Fi and modem identity, so a real
  # board has to create it before verification. wx-start.sh carries the generators but no
  # longer calls them on its own.
  for script in /root/sim-identity.sh /root/g98-wifi-identity.sh; do
    [[ -x "$script" ]] || continue
    "$script" "$name" >/dev/null || die "$script failed for $name"
  done
}

install_apps() {
  local index=$1 unpacked=$2 name staging result host_copy
  name=wx$index
  while IFS= read -r apk; do
    [[ -n "$apk" ]] || continue
    staging=".repro-install-${apk}"
    host_copy=$(python3 -c 'import pathlib,sys; print(pathlib.Path("/") / "srv/vmdata" / sys.argv[1] / "local/tmp" / sys.argv[2])' "$name" "$staging")
    cp -- "$unpacked/$apk" "$host_copy"
    chmod 0644 "$host_copy"
    if ! result=$(docker exec "$name" pm install -r -g "/data/local/tmp/$staging" 2>&1); then
      rm -f -- "$host_copy"
      printf 'bootstrap: pm install failed for %s: %s\n' "$name" "$result" >&2
      return 1
    fi
    rm -f -- "$host_copy"
    grep -q '^Success' <<<"$result" || { printf 'bootstrap: package manager rejected %s on %s\n' "$apk" "$name" >&2; return 1; }
  done < <(python3 - "$MANIFEST" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle: doc = json.load(handle)
for package in doc["apps"]["packages"]: print(package["archive_name"])
PY
)
  record_apps_installed "$name"
}
wifi_ready() {
  # VALIDATED alone is not proof of a working link: a container can keep reporting a validated
  # network after its DHCP lease is gone. Require an address and a route that leaves through wlan0.
  docker exec "$1" sh -c '
    dumpsys connectivity 2>/dev/null | grep -q "Transports: WIFI.*VALIDATED" || exit 1
    ip -4 -o addr show dev wlan0 2>/dev/null | grep -q "inet " || exit 1
    ip route get 223.5.5.5 2>/dev/null | grep -q "dev wlan0"
  ' >/dev/null 2>&1
}

attach_wifi_network() {
  # The host AP set is built once from every instance's g98-wifi.prop when the unit starts, so a
  # board that was already advertising Wi-Fi before this rebuild keeps serving the previous SSIDs
  # and no container can associate. Restart the unit, then let each instance join its own AP.
  [[ -x /root/g98-wifi-attach.sh ]] || return 0
  systemctl restart g98-wifi-ap.service || die "g98-wifi-ap.service restart failed"
  systemctl start g98-netup.service 2>/dev/null || true
  local index unit
  for index in 1 2 3 4 5; do
    for unit in "g98-wx${index}-ap-recovery.service" "g98-wx${index}-rescan.timer"; do
      [[ -f "/etc/systemd/system/$unit" ]] || continue
      systemctl is-active --quiet "$unit" || systemctl start "$unit" || echo "bootstrap: $unit did not start; continuing" >&2
    done
  done
  local index attempt
  for index in 1 2 3 4 5; do
    for attempt in $(seq 1 40); do
      wifi_ready "wx$index" && break
      /root/g98-wifi-attach.sh "wx$index" >>/var/log/g98-netup.log 2>&1 || true
      sleep 3
    done
    wifi_ready "wx$index" || die "wx$index Wi-Fi did not come up (VALIDATED + wlan0 address + route)"
  done
}

provision_instances() {
  stage provision
  if [[ "$NO_PROVISION" = 1 ]]; then echo "skipped by --no-provision; no token, identities, TLS, wx data or containers created"; return; fi
  local template apps index boot unit
  template=$(mktemp -d "$STATE_ROOT/template.XXXXXX"); rmdir "$template"
  apps=$(mktemp -d "$STATE_ROOT/apps.XXXXXX"); rmdir "$apps"
  archive_extract template "$(asset_for_role android-runtime-template)" "$template"
  archive_extract apps "$(asset_for_role apps)" "$apps"
  copy_template_instances "$template"
  if [[ -n "$DESTROOT" ]]; then
    echo "staged five instances and application plan; no Docker/systemctl command was run"
    return
  fi
  for index in 1 2 3 4 5; do
    systemctl enable "g98-wx@${index}.service"
    systemctl start "g98-wx@${index}.service"
    boot=0
    for _ in $(seq 1 180); do
      boot=$(docker exec "wx$index" getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
      [[ "$boot" = 1 ]] && break
      sleep 2
    done
    [[ "$boot" = 1 ]] || die "wx$index boot_completed timeout"
    record_rootfs_booted "wx$index"
    generate_identities "wx$index"
    install_apps "$index" "$apps"
    for unit in "g98-wx${index}-ap-recovery.service" "g98-wx${index}-rescan.timer"; do
      # Only enable here: the recovery unit needs g98-wifi-ap.service to be up (Requisite=), and the
      # AP is deliberately held back until every instance exists. attach_wifi_network starts them.
      [[ -f "/etc/systemd/system/$unit" ]] && systemctl enable "$unit"
    done
  done
  attach_wifi_network
}
run_verify() {
  stage verify
  local -a args=(--manifest "$MANIFEST")
  [[ -z "$DESTROOT" ]] || args+=(--destdir "$DESTROOT")
  [[ "$SKIP_KERNEL" = 0 ]] || args+=(--skip-kernel)
  [[ "$NO_PROVISION" = 0 ]] || args+=(--no-provision)
  bash "$SCRIPT_DIR/verify.sh" "${args[@]}"
}
preflight
fetch_assets
install_kernel
install_runtime
load_image
provision_instances
run_verify
if [[ -n "$DESTROOT" ]]; then printf '\nbootstrap: PASS (destdir rehearsal)\n'; else printf '\nbootstrap: PASS (real ARM64 installation)\n'; fi
