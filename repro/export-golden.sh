#!/usr/bin/env bash
# Export the golden G98 board without accounts, private data, credentials or backups.
# Run on the ARM64 board. The optional wx5 template briefly stops wx5; see --help.
set -euo pipefail
umask 077

ANDROID_NAME=android-13-fuxi-v14-arm64.tar.gz
ANDROID_SHA256=349ac9602573137d0ca50eb0564a6489038994d062adf4d1fba81b511e927dd8
ANDROID_IMAGE_ID=sha256:8c550caddf867f10d172d44656d9f3efacbc6a1635182e18648088896f1b3d8f
WX_START_SHA256=4ff8b60c3cbe1503f626a2506b43ae4cdbde429f14925a23d343f1cca7614875
SOURCE_REL=/root/kbuild/linux-6.18.y
ROOT=${G98_EXPORT_ROOT:-/}
ROOT=${ROOT%/}
KREL=${G98_EXPORT_KREL:-$(uname -r)}
HASH_LOG=${G98_EXPORT_HASH_LOG:-}
SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-0}
WX5_NEEDS_RESTORE=0
WX5_TOUCH_ACTIVE=0
STAGE=

# Only these regular files directly below /root are eligible. No recursive /root copy.
ROOT_RUNTIME_FILES=(
  camera_v7.so g98-sensors.dex inputd.jar keepf ffmpeg pivot-init pivot-init.phase3
  g98-camd.py g98-camd-prep.sh g98-camd-adopt.sh g98-netup.sh g98-netup-all.sh
  g98-battery-sim.py g98-thermald.py g98-zram-setup.sh g98-wifi-ap.sh
  g98-wifi-attach.sh g98-wifi-detach.sh g98-wifi-rebuild.sh g98-wifi-visible.sh
  g98-wifi-drift.sh g98-wifi-home.sh g98-wifi-identity.sh sim-identity.sh
  netns_dns.py reset_wx_loops.py console3.py cloudphone_api.py capd.py frame_pump.py
  mmguard.sh recam.sh wx-start.sh wx-touch.py wx-touchd.py camidle.sh cam-source.sh
  cam-bringup.sh adb-ports.sh g98-wake.sh harden-vendor.sh phone_setup.py persona.py
  g98-release.sh g98-deploy.sh g98-tls.crt v4l2keep
)
LOCAL_RUNTIME_FILES=(
  /usr/local/bin/g98-memlimit.sh /usr/local/bin/g98-trim.sh
  /usr/local/bin/g98-thermald.py /usr/local/bin/g98-zram-setup.sh
  /usr/local/bin/g98-tcp-keepalive
  /usr/local/sbin/g98-load-selinux /usr/local/sbin/g98-load-selinux-stage2.sh
  /usr/local/sbin/selinux_load /usr/local/sbin/g98-nic-mac-fix.sh
  /usr/local/sbin/g98-wx1-ap-recovery /usr/local/sbin/g98-wx2-ap-recovery
  /usr/local/sbin/g98-wx3-ap-recovery /usr/local/sbin/g98-wx4-ap-recovery
  /usr/local/sbin/g98-wx5-ap-recovery
)
UNIT_RUNTIME_FILES=(
  /etc/systemd/system/g98-api.service /etc/systemd/system/g98-battery-sim.service
  /etc/systemd/system/g98-camd.service /etc/systemd/system/g98-camidle.service
  /etc/systemd/system/g98-dashboard.service /etc/systemd/system/g98-mediamtx.service
  /etc/systemd/system/g98-memlimit.service /etc/systemd/system/g98-memlimit.timer
  /etc/systemd/system/g98-netup.service /etc/systemd/system/g98-selinux-policy.service
  /etc/systemd/system/g98-thermald.service
  /etc/systemd/system/g98-trim.service /etc/systemd/system/g98-trim.timer
  /etc/systemd/system/g98-wifi-ap.service /etc/systemd/system/g98-wx-touchd@.service
  /etc/systemd/system/g98-wx@.service /etc/systemd/system/g98-zram.service
  /etc/systemd/system/g98-wx1-ap-recovery.service /etc/systemd/system/g98-wx1-rescan.service /etc/systemd/system/g98-wx1-rescan.timer
  /etc/systemd/system/g98-wx2-ap-recovery.service /etc/systemd/system/g98-wx2-rescan.service /etc/systemd/system/g98-wx2-rescan.timer
  /etc/systemd/system/g98-wx3-ap-recovery.service /etc/systemd/system/g98-wx3-rescan.service /etc/systemd/system/g98-wx3-rescan.timer
  /etc/systemd/system/g98-wx4-ap-recovery.service /etc/systemd/system/g98-wx4-rescan.service /etc/systemd/system/g98-wx4-rescan.timer
  /etc/systemd/system/g98-wx5-ap-recovery.service /etc/systemd/system/g98-wx5-rescan.service /etc/systemd/system/g98-wx5-rescan.timer
)
HOST_CONFIG_FILES=(
  /etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf
  /etc/modules-load.d/g98-egress.conf /etc/modules-load.d/g98-iptables.conf
  /etc/modules-load.d/g98_battery.conf
  /etc/sysctl.d/99-g98-memory.conf /etc/sysctl.d/99-g98-coredump.conf
)
WEBCONSOLE_FILES=(
  /root/webconsole/server.py /root/webconsole/static/app.js
  /root/webconsole/static/index.html /root/webconsole/static/style.css
)
APEX_NAMES=(
  com.android.tzdata com.android.adservices com.android.appsearch
  com.android.extservices com.android.ipsec com.android.media.swcodec
  com.android.mediaprovider com.android.neuralnetworks
  com.android.ondevicepersonalization com.android.os.statsd
  com.android.scheduling com.android.sdkext com.android.uwb
)

usage() {
  cat <<'EOF'
Usage: export-golden.sh [--with-wx5-runtime]

Environment:
  OUT                 Release directory (default /root/g98-repro-release).
  SOURCE_DATE_EPOCH   Archive timestamp (default 0 for repeatable archives).

The default exports kernel/runtime/apps/provenance tar.gz files and SHA256SUMS,
and verifies the pre-exported Android v14 tar in OUT. --with-wx5-runtime also
exports android-runtime-template.tar.gz from the final wx5 rootfs. This option
stops the managed wx5 unit, restores it on every exit, and verifies Android boot,
a read-only loop root and all 13 read-only APEX mounts before publication.

G98_EXPORT_ROOT, G98_EXPORT_KREL and G98_EXPORT_HASH_LOG exist for offline tests.
EOF
}

die() { printf 'export-golden: %s\n' "$*" >&2; exit 1; }
root_path() { printf '%s%s' "$ROOT" "$1"; }

safe_rel() {
  local rel=$1 part
  [[ -n $rel && $rel != /* && $rel != *$'\n'* && $rel != *$'\r'* && $rel != *$'\t'* ]] || return 1
  IFS=/ read -r -a _parts <<< "$rel"
  for part in "${_parts[@]}"; do
    [[ -n $part && $part != . && $part != .. ]] || return 1
  done
}

forbidden_rel() {
  local rel=${1,,} base
  base=${rel##*/}
  case "/$rel/" in
    */.ssh/*|*/.git/*|*/.orig-g98/*|*/.pre/*|*/__pycache__/*) return 0 ;;
  esac
  case "$rel" in
    tests/run_regression.sh|*/tests/run_regression.sh) return 0 ;;
  esac
  case "$base" in
    .persona-secret|g98-tls.key|cloudphone.token|egress.conf|wx-identities.conf|\
    _stage2_gen_domain_permissive.py|g98-backend-tunnel.service|g98-cam-tunnel.service|\
    g98-sensors-seed.txt|g98-wifi.prop|persona.json|modem.prop|mount.log|\
    .env|.env.*|.bash_history|id_rsa*|id_ed25519*|*token*|*secret*|*credential*|\
    *.key|*.pem|*.p12|*.pfx|*.jks|*.keystore|*.log|*.log.*|*.bak|*.bak.*|*.bak_*|\
    *.backup*|*.old|*.old.*|*.orig|*.orig.*|*.orig-g98|*.pre|*.pre.*|*.save|*.save.*|*~)
      return 0 ;;
  esac
  return 1
}

record_live_hash() {
  local src=$1 rel=$2 hash
  [[ -n $HASH_LOG ]] || return 0
  hash=$(sha256sum -- "$src" | awk '{print $1}')
  printf '%s  %s\n' "$hash" "$rel" >> "$HASH_LOG"
}

copy_one() {
  local rel=$1 dest_root=$2 src dst
  safe_rel "${rel#/}" || die "unsafe source path: $rel"
  rel=/${rel#/}
  forbidden_rel "$rel" && { printf 'export-golden: forbidden path: %s\n' "$rel" >&2; return 1; }
  src=$(root_path "$rel")
  [[ -f $src && ! -L $src ]] || return 0
  dst=$dest_root$rel
  mkdir -p -- "$(dirname -- "$dst")"
  cp -a -- "$src" "$dst"
  record_live_hash "$src" "$rel"
}

require_copy() {
  local rel=$1 dest_root=$2 src
  src=$(root_path "$rel")
  [[ -f $src && ! -L $src ]] || die "required regular file missing: $rel"
  copy_one "$rel" "$dest_root"
  [[ -f $dest_root$rel ]] || die "failed to collect: $rel"
}

# Copy an allowed directory without following symlinks or admitting denied names.
copy_tree_filtered() {
  local src=$1 dst=$2 entry rel target resolved
  [[ -d $src && ! -L $src ]] || return 0
  dst=$(realpath -m -- "$dst")
  mkdir -p -- "$dst"
  while IFS= read -r -d '' entry; do
    rel=${entry#"$src"/}
    [[ $entry == "$src" ]] && rel=
    if [[ -n $rel ]] && { ! safe_rel "$rel" || forbidden_rel "$rel"; }; then
      [[ -n $rel ]] && printf 'export-golden: excluded %s\n' "$entry"
      continue
    fi
    if [[ -d $entry && ! -L $entry ]]; then
      mkdir -p -- "$dst/$rel"
    elif [[ -f $entry && ! -L $entry ]]; then
      mkdir -p -- "$(dirname -- "$dst/$rel")"
      cp -a -- "$entry" "$dst/$rel"
      record_live_hash "$entry" "${entry#"$ROOT"}"
    elif [[ -L $entry ]]; then
      # build/source point to the kernel worktree, not to runtime module payloads.
      [[ $src == */lib/modules/* && ( $rel == build || $rel == source ) ]] && continue
      target=$(readlink -- "$entry")
      [[ $target != /* && $target != *$'\n'* && $target != *$'\r'* ]] || {
        printf 'export-golden: unsafe symlink: %s\n' "$entry" >&2; return 1;
      }
      mkdir -p -- "$(dirname -- "$dst/$rel")"
      resolved=$(realpath -m -- "$(dirname -- "$dst/$rel")/$target")
      [[ $resolved == "$dst" || $resolved == "$dst"/* ]] || {
        printf 'export-golden: escaping symlink: %s\n' "$entry" >&2; return 1;
      }
      ln -s -- "$target" "$dst/$rel"
    fi
  done < <(find "$src" -mindepth 0 \
    \( -type d \( -name .ssh -o -name .git -o -name .orig-g98 -o -name .pre -o -name __pycache__ \) -prune \) \
    -o -print0)
}

copy_boot_file() {
  local dest=$1 rel src resolved
  shift
  for rel in "$@"; do
    src=$(root_path "$rel")
    [[ -e $src ]] || continue
    if [[ -L $src ]]; then
      resolved=$(readlink -f -- "$src")
      [[ $resolved == "$(root_path /boot)"/* && -f $resolved ]] || die "unsafe /boot alias: $rel"
      forbidden_rel "$rel" && die "forbidden /boot alias: $rel"
      mkdir -p -- "$dest/boot"
      cp -aL -- "$src" "$dest$rel"
      record_live_hash "$resolved" "$rel"
    else
      require_copy "$rel" "$dest"
    fi
    return 0
  done
  die "missing required /boot artifact (tried: $*)"
}

copy_boot_dtb() {
  local dest=$1 rel src resolved
  for rel in /boot/dtb-"$KREL" /boot/dtb; do
    src=$(root_path "$rel")
    [[ -d $src ]] || continue
    if [[ -L $src ]]; then
      resolved=$(readlink -f -- "$src")
      [[ $resolved == "$(root_path /boot)"/* && -d $resolved ]] || die "unsafe DTB alias: $rel"
      copy_tree_filtered "$resolved" "$dest$rel"
    else
      copy_tree_filtered "$src" "$dest$rel"
    fi
    [[ -n $(find "$dest$rel" -type f -print -quit) ]] || die "empty DTB directory: $rel"
    return 0
  done
  die "missing current DTB directory"
}

collect_kernel() {
  local dest=$1 src diff=$1/source/g98-linux.diff
  mkdir -p -- "$dest/source"
  copy_boot_file "$dest" /boot/vmlinuz-"$KREL" /boot/Image-"$KREL" /boot/Image
  copy_boot_file "$dest" /boot/uInitrd-"$KREL" /boot/initrd.img-"$KREL" /boot/uInitrd /boot/initrd.img
  copy_boot_file "$dest" /boot/System.map-"$KREL" /boot/System.map
  copy_boot_file "$dest" /boot/config-"$KREL" /boot/config
  copy_boot_dtb "$dest"
  src=$(root_path /lib/modules/$KREL)
  [[ -d $src && ! -L $src ]] || die "missing current modules: /lib/modules/$KREL"
  copy_tree_filtered "$src" "$dest/lib/modules/$KREL"
  src=$(root_path "$SOURCE_REL")
  [[ -d $src/.git ]] || die "kernel source is not a Git checkout: $SOURCE_REL"
  git -C "$src" rev-parse --verify HEAD > "$dest/source/source-commit"
  git -C "$src" diff --binary --full-index HEAD -- . \
    ':(exclude).orig-g98/**' ':(exclude).pre/**' \
    ':(exclude)**/.orig-g98/**' ':(exclude)**/.pre/**' \
    ':(exclude)**/*.orig-g98' ':(exclude)**/*.pre' > "$diff"
  require_copy "$SOURCE_REL/.config" "$dest/source-config"
  mv -- "$dest/source-config$SOURCE_REL/.config" "$dest/source/.config"
  rm -rf -- "$dest/source-config"
}

collect_webconsole() {
  local dest=$1 unit=/etc/systemd/system/g98-webconsole.service rel complete=1
  [[ -f $(root_path "$unit") && ! -L $(root_path "$unit") ]] || return 0
  for rel in "${WEBCONSOLE_FILES[@]}"; do
    [[ -f $(root_path "$rel") && ! -L $(root_path "$rel") ]] || complete=0
  done
  {
    printf '%s\n' 'Runtime scope: explicit files and units only; no accounts, private vmdata, logs or backups.'
    printf '%s\n' 'webconsole boards.json, env, certificates, keys, caches and backups are excluded; boards.json is regenerated on the target.'
    if [[ $complete == 1 ]]; then
      printf '%s\n' 'g98-webconsole.service included with server.py and static/app.js,index.html,style.css only.'
    else
      printf '%s\n' 'g98-webconsole.service omitted because its four-file static code closure is incomplete.'
    fi
  } > "$dest/RUNTIME-SCOPE.txt"
  [[ $complete == 1 ]] || return 0
  require_copy "$unit" "$dest"
  for rel in "${WEBCONSOLE_FILES[@]}"; do require_copy "$rel" "$dest"; done
}

sanitize_site_identities() {
  # The attach helper carries the golden site's router identity as a literal fallback.
  # Exported copies keep the same logic with empty fallbacks: a rebuilt board supplies
  # G98_WIFI_SSID/G98_WIFI_PSK or the per-container local/tmp/g98-wifi.prop.
  python3 - "$1" <<'PY'
import pathlib, re, sys
target = pathlib.Path(sys.argv[1]) / "root" / "g98-wifi-attach.sh"
if not target.is_file():
    # copy_one already guarantees the file exists on a real host; synthetic trees skip it.
    raise SystemExit(0)
data = target.read_bytes()
pattern = re.compile(rb"(?m)^(SSID|PSK)=(\$\{\1:-)[^}\r\n]*\}(\r?)$")
clean, count = pattern.subn(rb"\1=\2}\3", data)
if count != 2:
    raise SystemExit("sanitize: expected 2 site identity fallbacks, found %d" % count)
target.write_bytes(clean)
PY
}

collect_runtime() {
  local dest=$1 rel name src unit actual
  for name in "${ROOT_RUNTIME_FILES[@]}"; do copy_one "/root/$name" "$dest"; done
  sanitize_site_identities "$dest"
  require_copy /srv/redroid/wx-start.sh "$dest"
  actual=$(sha256sum -- "$(root_path /srv/redroid/wx-start.sh)" | awk '{print $1}')
  [[ $actual == "$WX_START_SHA256" ]] || die "wx-start.sh live SHA256 mismatch"
  require_copy /srv/redroid/wx-touchd.py "$dest"
  # The streaming binary and its non-secret configuration are separately allowlisted.
  copy_one /root/mediamtx_dir/mediamtx "$dest"
  copy_one /root/mediamtx_dir/mediamtx.yml "$dest"
  copy_tree_filtered "$(root_path /root/artifacts)" "$dest/root/artifacts"
  copy_tree_filtered "$(root_path /root/l23-stage2)" "$dest/root/l23-stage2"
  copy_tree_filtered "$(root_path /root/rt-hooks)" "$dest/root/rt-hooks"
  for rel in "${LOCAL_RUNTIME_FILES[@]}"; do copy_one "$rel" "$dest"; done
  require_copy /etc/g98/policy-full3.bin "$dest"
  for rel in "${HOST_CONFIG_FILES[@]}"; do require_copy "$rel" "$dest"; done
  for rel in "${UNIT_RUNTIME_FILES[@]}"; do
    src=$(root_path "$rel")
    [[ -f $src && ! -L $src ]] || continue
    unit=${rel##*/}
    require_copy "$rel" "$dest"
    if [[ -d $src.d && ! -L $src.d ]]; then
      copy_tree_filtered "$src.d" "$dest/etc/systemd/system/$unit.d"
    fi
  done
  collect_webconsole "$dest"
}

collect_apps() {
  local dest=$1 found rel
  mkdir -p -- "$dest"
  local specs=(
    'wechat879.apk|/srv/redroid/apk/wechat879.apk|/root/artifacts/wechat879.apk|/root/wechat879.apk'
    'workphone-agent.apk|/srv/redroid/apk/workphone-agent.apk|/root/artifacts/workphone-agent.apk|/root/workphone-agent.apk|/srv/redroid/apk/workphone-agent/agent.apk'
    'workphone-probe.apk|/root/artifacts/workphone-probe.apk|/srv/redroid/apk/workphone-probe.apk|/srv/redroid/apk/workphone-agent/probe.apk|/root/workphone-agent/probe.apk|/root/artifacts/workphone-agent/probe.apk|/opt/workphone-agent/probe.apk'
  )
  local spec output candidates
  for spec in "${specs[@]}"; do
    IFS='|' read -r output candidates <<< "$spec"
    found=0
    IFS='|' read -r -a paths <<< "$candidates"
    for rel in "${paths[@]}"; do
      if [[ -f $(root_path "$rel") && ! -L $(root_path "$rel") ]]; then
        require_copy "$rel" "$dest.source"
        mv -- "$dest.source$rel" "$dest/$output"
        found=1
        break
      fi
    done
    [[ $found == 1 ]] || die "required APK not found: $output"
  done
  rm -rf -- "$dest.source"
  write_tree_sums "$dest"
}

# Copy only final locked boot files. Output is boot-data/, never source-shaped wx5 data.
collect_wx5_boot_assets() {
  local dest=$1 base=/srv/vmdata/wx5 src name blocks expected extra script base_name
  local rel size tmp=$dest.source
  local -A seen=()
  local count=0
  local static_assets=(
    local/hal/android.hardware.thermal@2.0-service.mock:480600
    local/hal/lar_patch2.so:2278240
    local/hal/lmkd.real:71040
    local/hal/sensors-hal.dex:88364
    local/hal/sensors_trace.bin.gz:15070277
    local/tmp/futexwake:709512
    local/tmp/g98_sensors_trace.bin:24504088
    local/tmp/inputd.jar:3819
  )
  src=$(root_path "$base")
  [[ -d $src && ! -L $src ]] || die "missing wx5 data directory"
  [[ -x $src/pivot-init && -f $src/pivot-init && ! -L $src/pivot-init ]] || die "invalid wx5 pivot-init"
  require_copy "$base/pivot-init" "$tmp"
  require_copy "$base/local/apeximg/images.list" "$tmp"
  while read -r name blocks expected extra; do
    [[ -z ${name:-} ]] && continue
    [[ -z ${extra:-} && $blocks =~ ^[0-9]+$ && $expected =~ ^[0-9a-f]{64}$ ]] || die "invalid images.list row"
    [[ $name == com.android.* && $name != */* && $name != *..* ]] || die "unsafe APEX name"
    [[ -z ${seen[$name]+x} ]] || die "duplicate APEX: $name"
    seen[$name]=1
    printf '%s  %s\n' "$expected" "$src/local/apeximg/$name.img" | sha256sum -c --status - || die "APEX hash mismatch: $name"
    require_copy "$base/local/apeximg/$name.img" "$tmp"
    count=$((count + 1))
  done < "$src/local/apeximg/images.list"
  [[ $count == ${#APEX_NAMES[@]} ]] || die "expected 13 APEX images, got $count"
  for name in "${APEX_NAMES[@]}"; do [[ -n ${seen[$name]+x} ]] || die "missing APEX: $name"; done
  for rel in "${static_assets[@]}"; do
    size=${rel##*:}
    rel=${rel%:*}
    require_copy "$base/$rel" "$tmp"
    [[ $(stat -c %s -- "$src/$rel") == "$size" ]] || die "unexpected static asset size: $rel"
  done
  [[ -d $src/local/tmp/.sysmeta/empty_hwsim && ! -L $src/local/tmp/.sysmeta/empty_hwsim ]] || die "missing empty_hwsim"
  [[ -z $(find "$src/local/tmp/.sysmeta/empty_hwsim" -mindepth 1 -print -quit) ]] || die "empty_hwsim is not empty"
  mkdir -p -- "$tmp$base/local/tmp/.sysmeta/empty_hwsim"
  mkdir -p -- "$dest"
  mv -- "$tmp$base" "$dest/boot-data"
  rm -rf -- "$tmp"
  src=$(root_path /srv/redroid/wx5.image_locked)
  [[ -f $src && ! -L $src && ! -s $src ]] || die "missing or non-empty wx5 locked marker"
  : > "$dest/boot-data/image_locked"
  printf 'target=/srv/redroid/wx5.image_locked\nsize=0\n' > "$dest/boot-data/image_locked.properties"
  # Account, radio, Wi-Fi, seed, identity, application and log files are absent by construction.
}

preflight_wx5_assets() {
  local saved_hash_log=${HASH_LOG:-} src
  src=$(root_path /srv/rootfs/wx5/rootfs.ext4)
  [[ -f $src && ! -L $src && -s $src ]] || die "invalid wx5 rootfs"
  # Reuse the exact collector validation without recording hashes twice or stopping wx5.
  HASH_LOG=
  collect_wx5_boot_assets "$STAGE/wx5-preflight"
  rm -rf -- "$STAGE/wx5-preflight" "$STAGE/wx5-preflight.source"
  HASH_LOG=$saved_hash_log
}

stop_wx5() {
  command -v systemctl docker e2fsck losetup >/dev/null
  systemctl is-active --quiet g98-wx@5.service || die "wx5 is not under an active managed unit"
  [[ $(docker inspect -f '{{.State.Running}}' wx5) == true ]] || die "wx5 is not running"
  [[ $(docker exec wx5 getprop sys.boot_completed | tr -d '\r') == 1 ]] || die "wx5 was not fully booted"
  if systemctl is-active --quiet g98-wx-touchd@5.service; then WX5_TOUCH_ACTIVE=1; fi
  WX5_NEEDS_RESTORE=1
  docker exec wx5 sync
  [[ $WX5_TOUCH_ACTIVE == 0 ]] || systemctl stop g98-wx-touchd@5.service
  systemctl stop g98-wx@5.service
  local state
  state=$(docker inspect -f '{{.State.Running}}' wx5 2>/dev/null || true)
  state=${state//[[:space:]]/}
  [[ -n $state ]] || state=absent
  if [[ $state == true ]]; then
    docker stop -t 60 wx5 >/dev/null
  fi
  # The managed unit's ExecStop intentionally runs docker rm -f wx5.
  state=$(docker inspect -f '{{.State.Running}}' wx5 2>/dev/null || true)
  state=${state//[[:space:]]/}
  [[ -n $state ]] || state=absent
  [[ $state == false || $state == absent ]] || die "wx5 did not stop (observed state: $state)"
  [[ -z $(losetup -j "$(root_path /srv/rootfs/wx5/rootfs.ext4)") ]] || die "wx5 rootfs still has a loop device"
}

verify_wx5() {
  local i boot=
  for i in $(seq 1 60); do
    boot=$(docker exec wx5 getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
    [[ $boot == 1 ]] && break
    sleep 3
  done
  [[ $boot == 1 ]] || { printf 'export-golden: wx5 boot timeout\n' >&2; return 1; }
  docker exec wx5 cat /proc/1/mountinfo | awk '
    $5 == "/" { root = ($6 ~ /^ro(,|$)/ && $3 ~ /^7:/) }
    $5 ~ /^\/system\/apex\/[^/]+$/ && $6 ~ /^ro(,|$)/ && $3 ~ /^7:/ { seen[$5]=1 }
    END { for (p in seen) n++; exit !(root && n == 13) }
  ' || { printf 'export-golden: wx5 locked root/APEX verification failed\n' >&2; return 1; }
}

restore_wx5() {
  [[ $WX5_NEEDS_RESTORE == 1 ]] || return 0
  systemctl start g98-wx@5.service
  verify_wx5
  [[ $WX5_TOUCH_ACTIVE == 0 ]] || systemctl start g98-wx-touchd@5.service
  WX5_NEEDS_RESTORE=0
}

collect_wx5_rootfs() {
  local dest=$1 src size hash copied_hash
  src=$(root_path /srv/rootfs/wx5/rootfs.ext4)
  [[ -f $src && ! -L $src && -s $src ]] || die "invalid wx5 rootfs"
  stop_wx5
  e2fsck -f -n "$src" >/dev/null 2>&1 || die "wx5 rootfs failed read-only e2fsck"
  mkdir -p -- "$dest"
  cp -a --sparse=always -- "$src" "$dest/rootfs.ext4"
  size=$(stat -c %s -- "$src")
  hash=$(sha256sum -- "$src" | awk '{print $1}')
  copied_hash=$(sha256sum -- "$dest/rootfs.ext4" | awk '{print $1}')
  [[ $hash == "$copied_hash" ]] || die "copied wx5 rootfs hash mismatch"
  record_live_hash "$src" /srv/rootfs/wx5/rootfs.ext4
  collect_wx5_boot_assets "$dest"
  printf 'raw_size_bytes=%s\nsource_sha256=%s\nsource_path=/srv/rootfs/wx5/rootfs.ext4\n' \
    "$size" "$hash" > "$dest/boot-data/rootfs.properties"
}

write_live_hashes() {
  python3 - "$1" "$2" <<'PY'
import pathlib, sys
source, output = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
seen = {}
for line in source.read_text("utf-8").splitlines():
    digest, path = line.split("  ", 1)
    previous = seen.setdefault(path, digest)
    if previous != digest:
        raise SystemExit(f"live file changed during export: {path}: {previous} -> {digest}")
output.write_text("".join(f"{digest}  {path}\n" for path, digest in sorted(seen.items())), encoding="utf-8")
PY
}

collect_provenance() {
  local dest=$1 kernel_stage=$2 actual docker_server
  mkdir -p -- "$dest"
  if [[ -r $(root_path /etc/os-release) ]]; then
    grep -E '^(ID|VERSION_ID|PRETTY_NAME|NAME|VERSION|ID_LIKE|VERSION_CODENAME)=' \
      "$(root_path /etc/os-release)" > "$dest/os-release.txt" || true
  fi
  printf 'release=%s\narchitecture=%s\n' "$KREL" "$(uname -m)" > "$dest/kernel.txt"
  cp -- "$kernel_stage/source/source-commit" "$dest/kernel-source-commit.txt"
  docker_server=$(docker version --format '{{.Server.Version}}') || die "Docker server unavailable"
  actual=$(docker image inspect --format '{{.Id}}' "$ANDROID_IMAGE_ID") || die "verified Android image is not loaded"
  [[ $actual == "$ANDROID_IMAGE_ID" ]] || die "Android image ID mismatch"
  printf 'server_version=%s\nandroid_image_id=%s\nandroid_tar_sha256=%s\n' \
    "$docker_server" "$actual" "$ANDROID_SHA256" > "$dest/docker.txt"
  cat > "$dest/apks.txt" <<'EOF'
wechat879.apk	com.tencent.mm	8.0.79	3200
workphone-agent.apk	com.salespartner.workphone.agent	1.15.13-rt-m5	2000041
workphone-probe.apk	com.salespartner.workphone.wechatprobe	1.11.17-rt-m5-probe	2000038
EOF
  dpkg-query -W -f='${Package}\t${Version}\n' | LC_ALL=C sort > "$dest/packages.tsv"
  if [[ -n $HASH_LOG && -f $HASH_LOG ]]; then
    write_live_hashes "$HASH_LOG" "$dest/live-sha256.txt" || die "a live file changed during export"
  fi
}

write_tree_sums() {
  local root=$1
  python3 - "$root" <<'PY'
import hashlib, os, pathlib, sys
root = pathlib.Path(sys.argv[1]).resolve()
out = root / "SHA256SUMS"
rows = []
for base, dirs, files in os.walk(root, followlinks=False):
    dirs.sort(); files.sort()
    for name in files:
        p = pathlib.Path(base) / name
        if p == out:
            continue
        if p.is_symlink():
            continue  # Safe links are recorded in FILES.manifest; sums cover regular files.
        if not p.is_file():
            raise SystemExit("export-golden: SHA256SUMS requires regular files")
        h = hashlib.sha256()
        with p.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        rows.append("%s  %s" % (h.hexdigest(), p.relative_to(root).as_posix()))
out.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
PY
}

write_manifest() {
  local root=$1 output=$2
  python3 - "$root" "$output" <<'PY'
import hashlib, os, pathlib, sys
root = pathlib.Path(sys.argv[1]).resolve()
out = pathlib.Path(sys.argv[2]).resolve()
rows = []
for base, dirs, files in os.walk(root, followlinks=False):
    dirs.sort(); files.sort()
    for name in dirs + files:
        p = pathlib.Path(base) / name
        rel = p.relative_to(root).as_posix()
        if p == out or p == root / "SHA256SUMS":
            continue
        if p.is_symlink():
            rows.append("L %s %s" % (os.readlink(p), rel))
        elif p.is_file():
            h = hashlib.sha256()
            with p.open("rb") as f:
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(block)
            rows.append("F %s %s" % (h.hexdigest(), rel))
rows.sort(key=lambda row: row.rsplit(" ", 1)[-1])
out.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
PY
}

make_archive() {
  local src=$1 output=$2 tmp=$2.tmp.$$
  rm -f -- "$tmp"
  tar --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 --numeric-owner \
    --format=gnu -cf - -C "$src" . | gzip -n > "$tmp"
  chmod 0644 "$tmp"
  mv -f -- "$tmp" "$output"
}

# The template layer carries a sparse ext4 image, so it keeps --sparse. gzip -n is
# used instead of zstd because the exporting host is not guaranteed to ship a zstd
# CLI, while the other four archives already rely on the same deterministic gzip.
make_sparse_archive() {
  local src=$1 output=$2 tmp=$2.tmp.$$
  rm -f -- "$tmp"
  tar --sparse --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 \
    --numeric-owner --format=gnu -cf - -C "$src" . | gzip -n -9 > "$tmp"
  chmod 0644 "$tmp"
  mv -f -- "$tmp" "$output"
}

validate_tree() { validate_payload tree "$1"; }
validate_archive() { validate_payload archive "$1"; }
validate_archive_metadata() { validate_payload metadata "$1"; }
validate_apps_layout() { validate_payload apps "$1"; }
validate_template_layout() { validate_payload template "$1"; }
validate_sums() { validate_payload sums "$1"; }

validate_payload() {
  local mode=$1 payload=$2
  python3 - "$mode" "$payload" <<'PY'
import hashlib, os, pathlib, posixpath, re, subprocess, sys, tarfile
mode, name = sys.argv[1:]
PRIVATE = re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----\r?\n(?:[A-Za-z][A-Za-z0-9-]*:[^\r\n]*\r?\n)*[A-Za-z0-9+/]{20,}")
JWT = re.compile(rb"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
URL_AUTH = re.compile(rb"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")
ASSIGN = re.compile(rb"(?i)(?<![A-Za-z0-9_])['\"]?((?:g98_)?(?:api[_-]?key|api[_-]?token|access[_-]?token|auth[_-]?token|cloudphone[_.-]?token|client[_-]?secret|proxy[_-]?password|account[_-]?password|ssh[_-]?password|password|passwd|secret|token|wechat[_-]?id|wx[_-]?id|psk|wpa[_-]?passphrase))['\"]?\s*[:=]\s*['\"]?([A-Za-z0-9/+_.=:-]{8,})(?![A-Za-z0-9_.]*\()")
SAFE_VALUES = {b"redacted", b"change_me", b"changeme", b"not-a-token", b"dummy-token"}
DENIED = {".ssh", ".git", ".orig-g98", ".pre", "__pycache__", ".persona-secret",
          "g98-tls.key", "cloudphone.token", "egress.conf", "wx-identities.conf",
          "_stage2_gen_domain_permissive.py", "g98-backend-tunnel.service", "g98-cam-tunnel.service",
          "g98-sensors-seed.txt", "g98-wifi.prop", "persona.json", "modem.prop", "mount.log"}
APPS = {"SHA256SUMS", "wechat879.apk", "workphone-agent.apk", "workphone-probe.apk"}
APEX = {"com.android." + n + ".img" for n in (
    "tzdata", "adservices", "appsearch", "extservices", "ipsec", "media.swcodec",
    "mediaprovider", "neuralnetworks", "ondevicepersonalization", "os.statsd",
    "scheduling", "sdkext", "uwb")}

def fail(kind, detail):
    raise SystemExit("export-golden: %s rejected: %s" % (kind, detail))

def check_rel(rel, kind="path"):
    if not rel or rel.startswith(("/", "\\")) or "\\" in rel or any(ord(c) < 32 for c in rel):
        fail(kind, "unsafe name")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts) or ":" in parts[0]:
        fail(kind, "absolute or traversal name")
    low = [p.lower() for p in parts]
    if any(p in DENIED for p in low) or "/".join(low).endswith("tests/run_regression.sh"):
        fail(kind, "denied file name")
    for p in low:
        if ("token" in p or "secret" in p or "credential" in p or
            p.endswith((".key", ".pem", ".p12", ".pfx", ".jks", ".keystore", ".log",
                        ".bak", ".old", ".orig", ".orig-g98", ".pre", ".save", "~")) or
            ".bak." in p or ".bak_" in p or ".backup" in p or ".log." in p):
            fail(kind, "secret, log or backup name")

def check_link(member_name, target, hard=False):
    if not target or target.startswith(("/", "\\")) or "\\" in target or any(ord(c) < 32 for c in target):
        fail("link", "unsafe target")
    base = "" if hard else posixpath.dirname(member_name)
    resolved = posixpath.normpath(posixpath.join(base, target))
    if resolved == ".." or resolved.startswith("../") or resolved.startswith("/"):
        fail("link", "escaping target")

def scan(stream, label):
    tail = b""
    while True:
        block = stream.read(1024 * 1024)
        if not block:
            break
        data = tail + block
        # Android images and ELF payloads embed arbitrary byte runs: "android.hidl.token::ITokenManager"
        # or a doc snippet "psk:0123456789abcdef" read as credentials. Only a real PEM body is
        # meaningful inside binary payloads, so the assignment/JWT/URL heuristics stay on text.
        binary = b"\x00" in data
        checks = ((PRIVATE, "private key"),) if binary else (
            (PRIVATE, "private key"), (JWT, "JWT"), (URL_AUTH, "credential URL"))
        for pattern, kind in checks:
            if pattern.search(data):
                fail("secret", kind + " in " + label)
        for match in (() if binary else ASSIGN.finditer(data)):
            value = match.group(2).lower().strip(b"'\"")
            if value in SAFE_VALUES:
                continue
            # Documented placeholders such as  "pod": "pod"  name the field, not a secret.
            if re.sub(rb"[^a-z0-9]", b"", match.group(1).lower()) == re.sub(rb"[^a-z0-9]", b"", value):
                continue
            fail("secret", "hard-coded credential assignment in " + label)
        tail = data[-4096:]

def check_tar(tf, metadata=False):
    for member in tf:
        normalized = posixpath.normpath(member.name)
        if normalized == ".":
            continue
        check_rel(normalized, "archive path")
        if member.issym() or member.islnk():
            check_link(normalized, member.linkname, member.islnk())
        elif not (member.isfile() or member.isdir()):
            fail("archive member", "special file")
        if member.isfile() and not metadata:
            stream = tf.extractfile(member)
            if stream is not None:
                with stream:
                    scan(stream, normalized)

def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def verify_sums(root):
    sums = root / "SHA256SUMS"
    if not sums.is_file() or sums.is_symlink():
        fail("layout", "missing SHA256SUMS")
    expected = set()
    for line in sums.read_text("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match:
            fail("layout", "malformed SHA256SUMS")
        digest, rel = match.groups()
        check_rel(rel, "checksum path")
        p = root / rel
        if not p.is_file() or p.is_symlink():
            fail("layout", "checksum target is not a regular file")
        if rel in expected:
            fail("layout", "duplicate checksum row")
        if file_hash(p) != digest:
            fail("layout", "checksum mismatch")
        expected.add(rel)
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and not p.is_symlink()}
    actual.discard("SHA256SUMS")
    if actual != expected:
        fail("layout", "SHA256SUMS does not cover every file")

def verify_apps(root):
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() or p.is_symlink()}
    if actual != APPS or any(p.is_symlink() for p in root.rglob("*")):
        fail("apps layout", "expected exactly three APKs and SHA256SUMS")
    verify_sums(root)

def verify_template(root):
    if {p.name for p in root.iterdir()} != {"rootfs.ext4", "boot-data", "SHA256SUMS"}:
        fail("template layout", "root must contain only rootfs.ext4, boot-data and SHA256SUMS")
    if any(p.is_symlink() for p in root.rglob("*")):
        fail("template layout", "links are forbidden")
    static = {"boot-data/" + rel for rel in (
        "local/hal/android.hardware.thermal@2.0-service.mock", "local/hal/lar_patch2.so",
        "local/hal/lmkd.real", "local/hal/sensors-hal.dex", "local/hal/sensors_trace.bin.gz",
        "local/tmp/futexwake", "local/tmp/g98_sensors_trace.bin", "local/tmp/inputd.jar")}
    apex_files = {"boot-data/local/apeximg/" + n for n in APEX | {"images.list"}}
    required = {"rootfs.ext4", "SHA256SUMS", "boot-data/pivot-init", "boot-data/image_locked",
                "boot-data/image_locked.properties"} | static | apex_files
    optional = {"boot-data/rootfs.properties", "boot-data/verification.txt"}
    allowed = required | optional
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    if not (root / "rootfs.ext4").is_file() or not (root / "rootfs.ext4").stat().st_size:
        fail("template layout", "missing or empty rootfs")
    if not actual <= allowed or not required <= actual:
        fail("template layout", "extra or missing boot data")
    allowed_dirs = {"boot-data/local/tmp/.sysmeta/empty_hwsim"}
    for rel in allowed | allowed_dirs:
        parent = posixpath.dirname(rel)
        while parent:
            allowed_dirs.add(parent)
            parent = posixpath.dirname(parent)
    actual_dirs = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir()}
    if actual_dirs != allowed_dirs:
        fail("template layout", "unexpected directory")
    apex = root / "boot-data/local/apeximg"
    lines = (apex / "images.list").read_text("ascii").splitlines()
    if len(lines) != 13:
        fail("template layout", "images.list drift")
    listed = set()
    for line in lines:
        parts = line.split()
        if len(parts) != 3 or not parts[1].isdigit() or not re.fullmatch(r"[0-9a-f]{64}", parts[2]):
            fail("template layout", "invalid images.list row")
        image = parts[0] + ".img"
        if image not in APEX or image in listed or file_hash(apex / image) != parts[2]:
            fail("template layout", "APEX identity or hash mismatch")
        listed.add(image)
    if listed != APEX:
        fail("template layout", "images.list drift")
    verify_sums(root)

if mode == "tree":
    root = pathlib.Path(name)
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs.sort(); files.sort()
        for item in dirs + files:
            p = pathlib.Path(base) / item
            rel = p.relative_to(root).as_posix()
            check_rel(rel)
            if p.is_symlink():
                check_link(rel, os.readlink(p))
            elif p.is_file():
                with p.open("rb") as stream:
                    scan(stream, rel)
            elif not p.is_dir():
                fail("tree member", "special file")
elif mode in ("archive", "metadata"):
    proc = None
    try:
        if name.endswith(".zst"):
            proc = subprocess.Popen(["zstd", "-dc", "--", name], stdout=subprocess.PIPE)
            tf = tarfile.open(fileobj=proc.stdout, mode="r|")
        else:
            tf = tarfile.open(name, mode="r:*")
        with tf:
            check_tar(tf, mode == "metadata")
        if proc is not None:
            proc.stdout.close()
            if proc.wait() != 0:
                fail("archive", "zstd integrity failure")
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill(); proc.wait()
elif mode in ("apps", "template", "sums"):
    root = pathlib.Path(name)
    if mode == "apps":
        verify_apps(root)
    elif mode == "template":
        verify_template(root)
    else:
        verify_sums(root)
else:
    raise SystemExit("unknown validation mode")
PY
}

verify_android() {
  local out=$1 actual
  [[ -f $out/$ANDROID_NAME && ! -L $out/$ANDROID_NAME ]] || die "missing $ANDROID_NAME"
  actual=$(sha256sum -- "$out/$ANDROID_NAME" | awk '{print $1}')
  [[ $actual == "$ANDROID_SHA256" ]] || die "Android v14 tar SHA256 mismatch"
  gzip -t -- "$out/$ANDROID_NAME" || die "Android v14 gzip integrity failure"
  validate_archive_metadata "$out/$ANDROID_NAME"
}

cleanup() {
  local rc=$?
  set +e
  if [[ $WX5_NEEDS_RESTORE == 1 ]]; then
    printf 'export-golden: restoring wx5 after interruption\n' >&2
    restore_wx5 || printf 'export-golden: WARNING: wx5 restoration needs manual verification\n' >&2
  fi
  [[ -z $STAGE ]] || rm -rf -- "$STAGE"
  return "$rc"
}

main() {
  local with_wx5=0 out stage name raw_hash
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --with-wx5-runtime) with_wx5=1; shift ;;
      -h|--help) usage; return 0 ;;
      *) usage >&2; return 2 ;;
    esac
  done
  out=${OUT:-/root/g98-repro-release}
  [[ $out == /* ]] || die "OUT must be an absolute path"
  [[ $EUID == 0 ]] || die "run as root on the golden board"
  command -v python3 tar git sha256sum docker dpkg-query realpath gzip >/dev/null
  mkdir -p -- "$out"
  STAGE=$(mktemp -d "$out/.export-golden.XXXXXX")
  trap cleanup EXIT INT TERM HUP
  stage=$STAGE
  : > "$stage/live-hashes"
  HASH_LOG=$stage/live-hashes
  mkdir -p -- "$stage"/{kernel,runtime,apps,provenance}
  printf '[1/6] kernel and source delta\n'
  collect_kernel "$stage/kernel"
  printf '[2/6] explicitly allowed host runtime\n'
  collect_runtime "$stage/runtime"
  printf '[3/6] exact three-APK contract\n'
  collect_apps "$stage/apps"
  verify_android "$out"
  if [[ $with_wx5 == 1 ]]; then
    printf '[4/6] final wx5 rootfs and locked boot assets (wx5 temporarily stopped)\n'
    mkdir -p -- "$stage/android-runtime-template"
    preflight_wx5_assets
    collect_wx5_rootfs "$stage/android-runtime-template"
    restore_wx5 || die "wx5 restoration/verification failed"
    cat > "$stage/android-runtime-template/boot-data/verification.txt" <<'EOF'
wx5_boot_completed=1
wx5_read_only_loop_root=1
wx5_read_only_apex_mounts=13
EOF
    write_tree_sums "$stage/android-runtime-template"
  else
    printf '[4/6] wx5 runtime template not requested\n'
  fi
  collect_provenance "$stage/provenance" "$stage/kernel"
  cat > "$stage/provenance/sanitized.txt" <<'EOF'
# Redactions applied to exported copies (the live host keeps its local values).
root/g98-wifi-attach.sh	SSID/PSK site fallbacks emptied; supply G98_WIFI_SSID and G98_WIFI_PSK
# android-runtime-template/rootfs.ext4 is an ext4/Android image: byte runs there are not
# text-scanned for credential assignments, only for real PEM private-key bodies.
EOF
  for name in kernel runtime provenance; do
    write_manifest "$stage/$name" "$stage/$name/FILES.manifest"
    write_tree_sums "$stage/$name"
    validate_tree "$stage/$name"
    validate_sums "$stage/$name"
  done
  validate_tree "$stage/apps"
  validate_apps_layout "$stage/apps"
  if [[ $with_wx5 == 1 ]]; then
    validate_tree "$stage/android-runtime-template"
    validate_template_layout "$stage/android-runtime-template"
  fi
  printf '[5/6] deterministic archives and post-export scans\n'
  for name in kernel runtime apps provenance; do
    make_archive "$stage/$name" "$stage/$name.tar.gz"
    validate_archive "$stage/$name.tar.gz"
  done
  if [[ $with_wx5 == 1 ]]; then
    make_sparse_archive "$stage/android-runtime-template" "$stage/android-runtime-template.tar.gz"
    validate_archive_metadata "$stage/android-runtime-template.tar.gz"
  fi
  ln -- "$out/$ANDROID_NAME" "$stage/$ANDROID_NAME"
  {
    for name in "$ANDROID_NAME" kernel.tar.gz runtime.tar.gz apps.tar.gz provenance.tar.gz; do
      raw_hash=$(sha256sum -- "$stage/$name" | awk '{print $1}')
      printf '%s  %s\n' "$raw_hash" "$name"
    done
    if [[ $with_wx5 == 1 ]]; then
      raw_hash=$(sha256sum -- "$stage/android-runtime-template.tar.gz" | awk '{print $1}')
      printf '%s  android-runtime-template.tar.gz\n' "$raw_hash"
    fi
  } | LC_ALL=C sort -k2,2 > "$stage/SHA256SUMS"
  (cd "$stage" && sha256sum -c SHA256SUMS >/dev/null)
  chmod 0644 "$stage/SHA256SUMS"
  printf '[6/6] all checks passed; publishing atomically\n'
  for name in kernel.tar.gz runtime.tar.gz apps.tar.gz provenance.tar.gz; do
    mv -f -- "$stage/$name" "$out/$name"
  done
  if [[ $with_wx5 == 1 ]]; then
    mv -f -- "$stage/android-runtime-template.tar.gz" "$out/android-runtime-template.tar.gz"
  fi
  # SHA256SUMS is the commit marker and is always replaced last.
  mv -f -- "$stage/SHA256SUMS" "$out/SHA256SUMS"
  printf 'EXPORT_OK=%s\n' "$out"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
