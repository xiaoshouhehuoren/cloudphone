#!/usr/bin/env bash
set -Eeuo pipefail
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$BASH_SOURCE")" && pwd)
MANIFEST="$SCRIPT_DIR/manifest.json"
DESTROOT=""
NO_PROVISION=0
SKIP_KERNEL=0
while (($#)); do
  case "$1" in
    --destdir) (($# >= 2)) || { echo "--destdir needs a directory" >&2; exit 2; }; DESTROOT=$2; shift 2 ;;
    --manifest) (($# >= 2)) || { echo "--manifest needs a file" >&2; exit 2; }; MANIFEST=$2; shift 2 ;;
    --no-provision) NO_PROVISION=1; shift ;;
    --skip-kernel) SKIP_KERNEL=1; shift ;;
    *) echo "verify: unknown argument: $1" >&2; exit 2 ;;
  esac
done
command -v python3 >/dev/null 2>&1 || { echo "verify: python3 is required" >&2; exit 1; }
[[ -f "$MANIFEST" ]] || { echo "verify: manifest not found" >&2; exit 1; }
if [[ -n "$DESTROOT" ]]; then
  [[ "$DESTROOT" != "/" ]] || { echo "verify: invalid destdir" >&2; exit 2; }
  [[ -d "$DESTROOT" ]] || { echo "verify: destdir does not exist" >&2; exit 2; }
  DESTROOT=$(CDPATH= cd -- "$DESTROOT" && pwd -P)
fi
python3 - "$DESTROOT" "$MANIFEST" "$NO_PROVISION" "$SKIP_KERNEL" <<'PY'
import hashlib, json, os, re, stat, sys
from pathlib import Path
root, manifest_path = Path(sys.argv[1] or "/"), Path(sys.argv[2])
destdir = bool(sys.argv[1])
no_provision, skip_kernel = sys.argv[3] == "1", sys.argv[4] == "1"
state = root / "var/lib/g98-repro"
def fail(message): raise SystemExit(f"verify: static check failed: {message}")
def load(path):
    try:
        with path.open(encoding="utf-8") as handle: return json.load(handle)
    except (OSError, ValueError) as exc: fail(f"cannot read {path.name}: {exc}")
def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""): digest.update(chunk)
    return digest.hexdigest()
def regular(path):
    if path.is_symlink() or not path.is_file(): fail(f"not a regular file: {path}")
def require_generated_properties(path, required, name):
    regular(path)
    values = {}
    try: lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError): fail(f"cannot read generated property file: {name}/{path.name}")
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"): continue
        key, separator, value = line.partition("=")
        if not separator or key not in required: continue
        if key in values: fail(f"duplicate generated property field: {name}/{path.name}: {key}")
        values[key] = value.strip()
    missing = sorted(key for key in required if not values.get(key))
    # Never include a property value in an exception or log: PSK/IMSI/IMEI are sensitive.
    if missing: fail(f"missing/empty generated property fields: {name}/{path.name}: {', '.join(missing)}")
manifest = load(manifest_path)
# lock.json pins the same bytes as manifest.json plus the out-of-band base image; a drift between
# them means one of the two files was edited by hand after export.
lock_path = manifest_path.with_name("lock.json")
if lock_path.is_file():
    lock = load(lock_path)
    if lock.get("schema_version") != 1 or lock.get("kind") != "g98-rebuild-lock": fail("invalid lock.json")
    if lock.get("release", {}).get("tag") != manifest.get("release", {}).get("tag"): fail("lock.json tag differs from manifest.json")
    if lock.get("android", {}).get("image_id") != manifest["android"]["image_id"]: fail("lock.json image id differs from manifest.json")
    base_os = lock.get("base_os") or {}
    if not re.fullmatch(r"[0-9a-f]{64}", str(base_os.get("sha256", ""))): fail("lock.json base-os digest is missing")
    if not isinstance(base_os.get("size"), int) or base_os["size"] <= 0: fail("lock.json base-os size is missing")
    locked = {asset.get("role"): asset for asset in lock.get("artifacts", [])}
    for asset in manifest["assets"]:
        role = asset["role"]
        # The base image is pinned in lock["base_os"], not among the release artifacts.
        if role == "base-os": continue
        if role not in locked: fail(f"lock.json is missing role: {role}")
        for field in ("name", "sha256", "size"):
            if locked[role].get(field) != asset.get(field): fail(f"lock.json differs from manifest.json: {role}.{field}")
owner = load(state / "install-owner.json")
if owner.get("schema_version") != 1 or not re.fullmatch(r"[0-9a-f]{32}", owner.get("install_id", "")): fail("invalid install-owner.json")
if owner.get("manifest_sha256") != sha256(manifest_path): fail("manifest differs from install-owner.json")
provision = load(state / "provision.json")
if provision.get("owner_id") != owner["install_id"] or provision.get("manifest_sha256") != owner["manifest_sha256"]: fail("provision record owner/manifest mismatch")
receipt = load(state / "download-receipt.json")
assets = receipt.get("assets", [])
by_role = {asset.get("role"): asset for asset in assets}
required = {"android-image", "runtime"}
if not skip_kernel: required.add("kernel")
if not no_provision: required.update({"android-runtime-template", "apps"})
missing = required - set(by_role)
if missing: fail(f"receipt missing roles: {sorted(missing)}")
asset_dir = (state / "assets").resolve()
for asset in assets:
    path = Path(asset.get("path", ""))
    if path.parent.resolve() != asset_dir or path.name != asset.get("name"): fail("receipt path escapes asset directory")
    regular(path)
    actual_size = path.stat().st_size
    if actual_size != asset.get("size"): fail(f"receipt size mismatch: {path.name}")
    if asset.get("sha256") != sha256(path): fail(f"receipt SHA-256 mismatch: {path.name}")
image = load(state / "image.json")
if image.get("image_id") != manifest["android"]["image_id"] or image.get("image_ref") != manifest["android"]["image_ref"]:
    fail("image record does not match manifest")
if image.get("asset_sha256") != by_role["android-image"].get("sha256"): fail("image record asset hash mismatch")
regular(root / "srv/redroid/wx-start.sh")
for relative in (
    "etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf",
    "etc/modules-load.d/g98-egress.conf", "etc/modules-load.d/g98-iptables.conf", "etc/modules-load.d/g98_battery.conf",
    "etc/sysctl.d/99-g98-memory.conf", "etc/sysctl.d/99-g98-coredump.conf",
):
    regular(root / relative)
runtime = load(state / "runtime.json")
if runtime.get("staged") is not destdir: fail("runtime staged flag does not match verification mode")
if not destdir and not runtime.get("daemon_reload"): fail("runtime did not record systemd daemon-reload")
if not destdir and not runtime.get("host_runtime_initialized"): fail("runtime did not record modules/sysctl/NetworkManager initialization")
if not skip_kernel:
    kernel = load(state / "kernel.json")
    release = kernel.get("release", "")
    if not re.fullmatch(r"[A-Za-z0-9._+~-]+", release): fail("kernel record has invalid KREL")
    if kernel.get("staged") is not destdir: fail("kernel staged flag does not match verification mode")
    boot = root / "boot"
    for alternatives in (("vmlinuz", "Image"), ("uInitrd", "initrd.img"), ("System.map",), ("config",)):
        if not any(path.is_file() and path.name.startswith(alternatives) for path in boot.iterdir()): fail(f"missing installed boot payload: {alternatives}")
    if not any((path.is_dir() and path.name.startswith("dtb")) or path.name.endswith((".dtb", ".dtbo")) for path in boot.iterdir()): fail("missing installed boot dtb payload")
    if not (root / "lib/modules" / release).is_dir(): fail("installed module directory does not match KREL")
    # The platform-bus fix hangs mtk_wifiN off a platform device named mtk_wmt_wifi.
    # An unpatched build leaves the radios under /sys/devices/virtual and the audit app scores them as fake NICs.
    wireless = root / "lib/modules" / release / "kernel/drivers/net/wireless/virtual"
    modules = sorted(wireless.glob("mac80211_hwsim.ko*")) if wireless.is_dir() else []
    if not modules: fail("installed mac80211_hwsim module is missing")
    payload = modules[0].read_bytes()
    if modules[0].suffix == ".xz":
        import lzma
        payload = lzma.decompress(payload)
    if b"mtk_wmt_wifi" not in payload: fail("installed mac80211_hwsim.ko lacks the platform-bus fix (rebuild from source/g98-linux.diff)")
web = root / "root/webconsole"
if (web / "server.py").is_file():
    boards_path, env_path = web / "boards.json", web / "env"
    regular(boards_path); regular(env_path)
    if os.name != "nt" and stat.S_IMODE(env_path.stat().st_mode) & 0o077: fail("webconsole env permissions must be 0600")
    boards = load(boards_path)
    expected_boards = {"boards": [{"id": "g98-local", "name": "G98 local", "url": "http://127.0.0.1:8099", "local": True}]}
    if boards != expected_boards: fail("webconsole boards.json is not the target-local contract")
    env = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator: env[key] = value
    if set(env) != {"G98_BOARD_ID", "G98_DEVICES"}: fail("webconsole env must contain exactly G98_BOARD_ID and G98_DEVICES")
    if not re.fullmatch(r"g98-[0-9a-f]{12}", env.get("G98_BOARD_ID", "")): fail("webconsole board id is not freshly generated")
    try: devices = json.loads(env.get("G98_DEVICES", ""))
    except ValueError: fail("webconsole G98_DEVICES is not JSON")
    expected_devices = [{"id": f"wx{i}", "name": f"wx{i}", "backend": "docker", "container": f"wx{i}", "config": {"cpu": 4, "memory_mb": 3072, "backend": "container", "camera": f"/dev/video{10 + 2 * (i - 1)}"}} for i in range(1, 6)]
    if devices != expected_devices: fail("webconsole device contract mismatch")
    for banned in ("cert.pem", "key.pem"):
        if (web / banned).exists() or (web / banned).is_symlink(): fail("webconsole TLS material must not be restored")
if no_provision:
    print("verify: static image/runtime/kernel/webconsole checks passed (provision skipped)")
    raise SystemExit(0)
token = root / "etc/g98/cloudphone.token"
regular(token)
if not re.fullmatch(r"[0-9a-f]{64}\n?", token.read_text(encoding="ascii")): fail("console token format")
if os.name != "nt" and stat.S_IMODE(token.stat().st_mode) & 0o077: fail("console token permissions must be 0600")
key, cert = root / "etc/g98/tls/console.key", root / "etc/g98/tls/console.crt"
regular(key); regular(cert)
if key.stat().st_size == 0 or cert.stat().st_size == 0: fail("empty TLS key/certificate")
if os.name != "nt" and stat.S_IMODE(key.stat().st_mode) & 0o077: fail("TLS private key permissions must be 0600")
identities = root / "srv/redroid/wx-identities.conf"
regular(identities)
lines = identities.read_text(encoding="ascii").splitlines()
if len(lines) != 5: fail("wx-identities.conf must contain five generated lines")
serial_values, mac_values, android_values = set(), set(), set()
for index, line in enumerate(lines, 1):
    fields = line.split()
    if len(fields) != 5 or fields[0] != f"wx{index}" or fields[3] != "-": fail("generated identity line format")
    serial, mac, android_id = fields[1], fields[2], fields[4]
    if not re.fullmatch(r"G98[0-9A-F]{14}", serial): fail("generated serial format")
    if not re.fullmatch(r"02(?::[0-9A-F]{2}){5}", mac): fail("generated local MAC format")
    if not re.fullmatch(r"[0-9a-f]{16}", android_id): fail("generated Android id format")
    serial_values.add(serial); mac_values.add(mac); android_values.add(android_id)
if min(map(len, (serial_values, mac_values, android_values))) != 5: fail("instance values must be unique")
instances = provision.get("instances", [])
if [entry.get("name") for entry in instances] != [f"wx{i}" for i in range(1, 6)]: fail("provision record instances")
APEX = ["com.android.tzdata", "com.android.adservices", "com.android.appsearch", "com.android.extservices", "com.android.ipsec", "com.android.media.swcodec", "com.android.mediaprovider", "com.android.neuralnetworks", "com.android.ondevicepersonalization", "com.android.os.statsd", "com.android.scheduling", "com.android.sdkext", "com.android.uwb"]
HAL = ["android.hardware.thermal@2.0-service.mock", "lar_patch2.so", "lmkd.real", "sensors-hal.dex", "sensors_trace.bin.gz"]
expected_archives = [package["archive_name"] for package in manifest["apps"]["packages"]]
seeds = set()
for entry in instances:
    name = entry["name"]
    rootfs = root / "srv/rootfs" / name / "rootfs.ext4"
    regular(rootfs)
    # A booted instance has already written into its ext4 image, so the pre-boot template hash is
    # only compared while the instance is still pristine; afterwards the recorded size must survive.
    if entry.get("rootfs_booted"):
        if entry.get("rootfs_size") and rootfs.stat().st_size != int(entry["rootfs_size"]):
            fail(f"booted rootfs size mismatch: {name}")
    elif sha256(rootfs) != entry.get("rootfs_sha256"):
        fail(f"rootfs hash mismatch: {name}")
    data = root / "srv/vmdata" / name
    for relative in ["pivot-init", "local/apeximg/images.list", "local/tmp/futexwake", "local/tmp/inputd.jar", "local/tmp/g98_sensors_trace.bin"]:
        regular(data / relative)
    for hal in HAL: regular(data / f"local/hal/{hal}")
    lines = (data / "local/apeximg/images.list").read_text(encoding="utf-8").splitlines()
    if len(lines) != 13: fail(f"images.list line count: {name}")
    names = []
    for line in lines:
        fields = line.split()
        if len(fields) != 3: fail(f"images.list format: {name}")
        apex, blocks, expected = fields
        names.append(apex)
        image_path = data / f"local/apeximg/{apex}.img"
        regular(image_path)
        if not blocks.isdigit() or image_path.stat().st_size != int(blocks) * 4096: fail(f"APEX blocks: {name}/{apex}")
        if sha256(image_path) != expected: fail(f"APEX hash: {name}/{apex}")
    if names != APEX: fail(f"APEX names/order: {name}")
    empty = data / "local/tmp/.sysmeta/empty_hwsim"
    if empty.is_symlink() or not empty.is_dir() or any(empty.iterdir()): fail(f"empty_hwsim: {name}")
    seed = data / "local/tmp/g98-sensors-seed.txt"
    regular(seed)
    value = seed.read_text(encoding="ascii")
    if not re.fullmatch(r"[0-9a-f]{32}", value): fail(f"sensor seed format: {name}")
    seeds.add(value)
    marker = root / "srv/redroid" / f"{name}.image_locked"
    regular(marker)
    if marker.stat().st_size != 0: fail(f"image lock marker is not empty: {name}")
    for banned in ("local/tmp/modem.prop", "local/tmp/persona.json", ".persona-secret", "image_locked", "image_locked.properties", "rootfs.properties", "verification.txt"):
        if (data / banned).exists() or (data / banned).is_symlink(): fail(f"forbidden identity/metadata file: {name}/{banned}")
    generated = {
        "local/tmp/g98-wifi.prop": ("brand", "ssid", "psk", "bssid", "band", "channel", "width", "txpower", "rssi", "neighbors"),
        "vendor/radio/modem.prop": ("iccid", "imsi", "imei", "msisdn", "mccmnc", "oplong", "opshort", "spn"),
    }
    if destdir:
        # wx-start has not run in a rehearsal, so no board-generated network/radio identity may exist.
        for relative in generated:
            if (data / relative).exists() or (data / relative).is_symlink(): fail(f"board-generated identity file in rehearsal: {name}/{relative}")
    else:
        # A real wx-start generates these target-local files. Validate only names/presence, never log values.
        for relative, fields in generated.items(): require_generated_properties(data / relative, fields, name)
    if list((data / "local/tmp").glob(".repro-install-*")): fail(f"APK temporary copy remains: {name}")
    if destdir:
        if not entry.get("apps_staged") or entry.get("apps_installed"): fail(f"rehearsal app plan state: {name}")
    else:
        if not entry.get("apps_installed") or entry.get("packages_installed") != expected_archives: fail(f"pm install success was not recorded for every package: {name}")
if len(seeds) != 5: fail("sensor seeds must be distinct")
print("verify: static asset, template, local-secret, and app-plan checks passed")
PY
if [[ -n "$DESTROOT" ]]; then
  echo "verify: PASS destdir rehearsal (no host Docker/apt/systemctl checks performed)"
  exit 0
fi
python3 - "$MANIFEST" "$NO_PROVISION" "$SKIP_KERNEL" <<'PY'
import json, re, subprocess, sys
with open(sys.argv[1], encoding="utf-8") as handle: manifest = json.load(handle)
no_provision, skip_kernel = sys.argv[2] == "1", sys.argv[3] == "1"
def run(args, timeout=30):
    try: return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT, timeout=timeout).strip()
    except subprocess.TimeoutExpired: raise SystemExit(f"verify: command timed out: {args[0]} {args[1] if len(args) > 1 else ''}")
    except (OSError, subprocess.CalledProcessError): raise SystemExit(f"verify: command failed: {args[0]} {args[1] if len(args) > 1 else ''}")
def show(unit, prop):
    try: return subprocess.check_output(["systemctl", "show", "--property=" + prop, "--value", unit], text=True, stderr=subprocess.DEVNULL, timeout=30).strip()
    except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError): return ""
expected_id = manifest["android"]["image_id"]
if run(["docker", "image", "inspect", manifest["android"]["image_ref"], "--format", "{{.Id}}"]) != expected_id:
    raise SystemExit("verify: Docker image id mismatch")
if not skip_kernel:
    with open("/var/lib/g98-repro/kernel.json", encoding="utf-8") as handle: kernel = json.load(handle)
    if run(["uname", "-r"]) != kernel["release"]: raise SystemExit("verify: running kernel does not match installed KREL; reboot manually and rerun")
with open("/var/lib/g98-repro/runtime.json", encoding="utf-8") as handle: runtime = json.load(handle)
for unit in runtime.get("enabled_units", []):
    if run(["systemctl", "is-enabled", unit]) != "enabled": raise SystemExit(f"verify: runtime unit is not enabled: {unit}")
    if not no_provision and run(["systemctl", "is-active", unit]) != "active": raise SystemExit(f"verify: runtime unit is not active: {unit}")
if not no_provision:
    APEX = {f"/system/apex/{name}" for name in ["com.android.tzdata", "com.android.adservices", "com.android.appsearch", "com.android.extservices", "com.android.ipsec", "com.android.media.swcodec", "com.android.mediaprovider", "com.android.neuralnetworks", "com.android.ondevicepersonalization", "com.android.os.statsd", "com.android.scheduling", "com.android.sdkext", "com.android.uwb"]}
    for index in range(1, 6):
        name = f"wx{index}"
        managed = f"g98-wx@{index}.service"
        if run(["systemctl", "is-enabled", managed]) != "enabled": raise SystemExit(f"verify: managed unit is not enabled: {managed}")
        for unit in (f"g98-wx{index}-ap-recovery.service", f"g98-wx{index}-rescan.timer"):
            load_state = run(["systemctl", "show", "--property=LoadState", "--value", unit])
            if load_state == "not-found": continue
            if load_state != "loaded": raise SystemExit(f"verify: cannot establish optional unit state: {unit}")
            if run(["systemctl", "is-enabled", unit]) != "enabled": raise SystemExit(f"verify: present per-instance unit is not enabled: {unit}")
            state = show(unit, "ActiveState")
            if unit.endswith(".timer"):
                if state != "active": raise SystemExit(f"verify: present per-instance unit is not active: {unit}")
            elif state not in ("active", "inactive"):
                raise SystemExit(f"verify: present per-instance unit is not settled: {unit} ({state})")
        inspection = json.loads(run(["docker", "inspect", name]))[0]
        if not inspection["State"]["Running"]: raise SystemExit(f"verify: {name} is not running")
        if inspection.get("Image") != expected_id: raise SystemExit(f"verify: {name} uses a different image")
        mountinfo = run(["docker", "exec", name, "cat", "/proc/1/mountinfo"]).splitlines()
        roots, apex_mounts = [], set()
        for line in mountinfo:
            fields = line.split()
            if len(fields) < 7: continue
            major = fields[2].split(":", 1)[0]
            options = fields[5].split(",")
            if fields[4] == "/" and fields[3] == "/": roots.append((major, options))
            if fields[4].startswith("/system/apex/") and major == "7" and "ro" in options: apex_mounts.add(fields[4])
        if not any(major == "7" and "ro" in options for major, options in roots): raise SystemExit(f"verify: {name} root is not loop-backed read-only")
        if apex_mounts != APEX: raise SystemExit(f"verify: {name} read-only loop APEX set mismatch ({len(apex_mounts)}/13)")
        # Android keeps the Wi-Fi default route in a per-network table and only marks it for app
        # traffic, so a bare "ip route show default" is empty on a perfectly routed container.
        # Ask the kernel which interface it would actually use for an upstream address.
        route_command = "ip route get 223.5.5.5 2>/dev/null | grep -q 'dev wlan0'"
        try: run(["docker", "exec", name, "sh", "-c", route_command])
        except SystemExit: raise SystemExit(f"verify: {name} has no Wi-Fi default route")
        addresses = run(["docker", "exec", name, "ip", "-o", "-4", "addr", "show", "scope", "global"])
        if not re.search(r"\binet\s+\d+\.\d+\.\d+\.\d+/", addresses): raise SystemExit(f"verify: {name} has no global IPv4 address")
        connectivity = run(["docker", "exec", name, "dumpsys", "connectivity"])
        has_default = re.search(r"(?m)^\s*Active default network:\s*\d+\s*$", connectivity)
        wifi_validated = re.search(r"\bTransports:\s*WIFI\b[^\n]*\bVALIDATED\b", connectivity)
        if not has_default or not wifi_validated: raise SystemExit(f"verify: {name} default network is not WIFI+VALIDATED")
        dns_command = "if command -v nslookup >/dev/null 2>&1; then timeout 8 nslookup www.baidu.com 223.5.5.5 >/dev/null 2>&1; else timeout 8 ping -c 1 -W 3 www.baidu.com >/dev/null 2>&1; fi"
        try: run(["docker", "exec", name, "sh", "-c", dns_command], timeout=12)
        except SystemExit: raise SystemExit(f"verify: {name} domestic DNS check failed or timed out")
        try: run(["docker", "exec", name, "sh", "-c", "timeout 8 ping -c 1 -W 3 223.5.5.5 >/dev/null 2>&1"], timeout=12)
        except SystemExit: raise SystemExit(f"verify: {name} public connectivity check failed or timed out")
        for package in manifest["apps"]["packages"]:
            dump = run(["docker", "exec", name, "dumpsys", "package", package["package"]])
            checks = [rf"\bversionName={re.escape(package['version_name'])}(?:\s|$)", rf"\bversionCode={package['version_code']}(?:\s|$)", rf"\bminSdk={package['min_sdk']}(?:\s|$)", rf"\btargetSdk={package['target_sdk']}(?:\s|$)"]
            if not all(re.search(pattern, dump) for pattern in checks): raise SystemExit(f"verify: {name} package/version mismatch: {package['package']}")
        auth_command = r'''found=0
for d in /data/data/com.tencent.mm /data/user/0/com.tencent.mm /data/data/com.salespartner.workphone.agent /data/user/0/com.salespartner.workphone.agent /data/data/com.salespartner.workphone.wechatprobe /data/user/0/com.salespartner.workphone.wechatprobe; do
  [ ! -d "$d" ] && continue
  find "$d" -type f -name _auth_key -size +0c -print -quit | grep -q . && found=1
  find "$d" -type f -size +0c \( -path '*/MicroMsg/*' -o -path '*/MMKV/*' -o -iname '*chat*' -o -iname '*account*' \) -print -quit | grep -q . && found=1
  find "$d" -type f -path '*/shared_prefs/*' -exec grep -E -l -m1 'auth_ishold[^[:alnum:]]+true|isLogin[^[:alnum:]]+true|auth_hold[^[:alnum:]]+true' {} + | grep -q . && found=1
done
[ "$found" = 0 ]'''
        try: run(["docker", "exec", name, "sh", "-c", auth_command])
        except SystemExit: raise SystemExit(f"verify: {name} contains effective authentication or substantive chat/account artifacts")
        print(f"verify: {name} running; units/image/root/13-APEX/WIFI-DNS/packages/clean-auth PASS")
print("verify: LIVE PASS")
PY
