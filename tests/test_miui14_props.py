"""Offline regression checks for the MIUI 14 property patch helper."""
import os
import subprocess as sp
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'host/g98-miui14-props.sh'
sp.run(['bash', '-n', SCRIPT], check=True)


def append(target):
    env = dict(os.environ, G98_MIUI14_PROPS_LIB_ONLY='1')
    return sp.run(['bash', '-c', '. "$1"; append_miui14_properties "$2"',
                   'test', str(SCRIPT), str(target)],
                  env=env, capture_output=True, text=True)


with TemporaryDirectory() as tmp:
    prop = Path(tmp, 'build.prop')
    original = b'ro.product.model=22041211AC\nro.build.version.release=13\n'
    prop.write_bytes(original)
    prop.chmod(0o600)

    first = append(prop)
    assert first.returncode == 0, first.stderr
    assert 'MIUI14_PROPS_APPENDED' in first.stdout
    patched = prop.read_bytes()
    assert patched.startswith(original)
    assert b'\n# G98 MIUI 14 version identity\n' in patched
    assert b'\nro.miui.ui.version.name=V140\n' in patched
    assert b'\nro.miui.ui.version.code=14\n' in patched
    assert (prop.stat().st_mode & 0o777) == 0o600
    assert (Path(tmp) / 'build.prop').stat().st_size == len(patched)

    again = append(prop)
    assert again.returncode == 0, again.stderr
    assert 'MIUI14_PROPS_ALREADY_PRESENT' in again.stdout
    assert prop.read_bytes() == patched

    # An existing, conflicting identity must fail without changing the file.
    conflict = Path(tmp, 'conflict.prop')
    conflict.write_bytes(b'ro.miui.ui.version.name=V130\n')
    before = conflict.read_bytes()
    bad = append(conflict)
    assert bad.returncode != 0
    assert 'different value' in bad.stderr
    assert conflict.read_bytes() == before

    # A partial exact line is completed without duplicating the existing one.
    partial = Path(tmp, 'partial.prop')
    partial.write_bytes(b'ro.miui.ui.version.name=V140\n')
    done = append(partial)
    assert done.returncode == 0, done.stderr
    text = partial.read_text()
    assert text.count('ro.miui.ui.version.name=V140\n') == 1
    assert text.count('ro.miui.ui.version.code=14\n') == 1
    assert 'MIUI14_PROPS_APPENDED' in done.stdout

source = SCRIPT.read_text()
assert source.index('systemctl stop "$UNIT"') < source.index('mount -o loop,rw "$IMG"')
assert source.index('mount -o loop,rw "$IMG"') < source.index('append_miui14_properties "$PROP"')
assert source.index('append_miui14_properties "$PROP"') < source.rindex('umount "$MOUNT"')
assert source.rindex('umount "$MOUNT"') < source.index('systemctl start "$UNIT"')
assert 'TOUCH_UNIT="g98-wx-touchd@${N}.service"' in source
assert source.rindex('systemctl start "$UNIT"') < source.rindex('systemctl start "$TOUCH_UNIT"')
assert 'systemctl is-active --quiet "$TOUCH_UNIT"' in source
assert 'G98_REQUIRE_RO' in (ROOT / 'host/pivot-init.c').read_text()

# The same identity must be part of every locked start, not just the one-off
# host tool: future/new rootfs images and Console resets go through wx-start.
wx = (ROOT / 'build/wx-start.sh').read_text()
assert wx.count('MIUI14_NAME=V140; MIUI14_CODE=14') == 3
assert wx.index('ensure_rootfs_miui14_props "$C"') < wx.index('docker start "$C"')
boot_pos = wx.index('[ "$B" = "1" ] || { echo "$C boot timeout"')
verify_pos = wx.index('  verify_running_miui14_props\n', boot_pos)
assert boot_pos < verify_pos
assert verify_pos < wx.index('  if ! docker exec "$C" cat /proc/1/mountinfo | awk', boot_pos)
assert verify_pos < wx.index('\nensure_runtime_hygiene\n', boot_pos)
# The EXIT trap must not depend on a function-local mount variable.
assert 'MIUI14_MOUNT_DIR=$mnt' in wx
assert 'umount "$MIUI14_MOUNT_DIR"' in wx


def wx_function(name):
    start = wx.index(name + '() {')
    return wx[start:wx.index('\n}\n', start) + 3]


prelude = wx[wx.index('MIUI14_PROPERTIES=('):wx.index('read -r S M P A')]
wx_functions = prelude + wx_function('miui14_properties_present') + wx_function('append_miui14_properties')


def wx_append(target):
    script = ('set -euo pipefail\nMIUI14_NAME=V140; MIUI14_CODE=14\n' + wx_functions
              + '\nappend_miui14_properties "$1"\n')
    return sp.run(['bash', '-c', script, 'test', str(target)], capture_output=True, text=True)


with TemporaryDirectory() as tmp:
    wx_prop = Path(tmp, 'wx-build.prop')
    wx_original = b'ro.product.model=22041211AC\nro.build.version.release=13\n'
    wx_prop.write_bytes(wx_original)
    wx_prop.chmod(0o600)
    first = wx_append(wx_prop)
    assert first.returncode == 0, first.stderr
    assert 'MIUI14_PROPS_APPENDED' in first.stdout
    assert wx_prop.read_bytes().startswith(wx_original)
    assert b'\nro.miui.ui.version.name=V140\n' in wx_prop.read_bytes()
    assert b'\nro.miui.ui.version.code=14\n' in wx_prop.read_bytes()
    assert (wx_prop.stat().st_mode & 0o777) == 0o600
    patched = wx_prop.read_bytes()
    again = wx_append(wx_prop)
    assert again.returncode == 0, again.stderr
    assert 'MIUI14_PROPS_ALREADY_PRESENT' in again.stdout
    assert wx_prop.read_bytes() == patched
    conflict = Path(tmp, 'wx-conflict.prop')
    conflict.write_bytes(b'ro.miui.ui.version.code=13\n')
    before = conflict.read_bytes()
    bad = wx_append(conflict)
    assert bad.returncode != 0
    assert 'different value' in bad.stderr
    assert conflict.read_bytes() == before

reset_source = (ROOT / 'host/console3.board.py').read_text()
reset_block = reset_source[reset_source.index('def reset_transaction('):reset_source.index('def start_reset(')]
assert "reset_command(['docker', 'start', cid]" not in reset_block
assert "initialize_reset_phone(name, apk, values, root / 'apk/g98-probe.apk')" in reset_block
# A reset also has to re-run uinput provisioning: wx-start starts with
# LatinIME and /data is replaced, so the touch unit reinstalls helper/IME/token
# and uinput_provision sets the steady-state Sogou default.
restore_start = reset_source.index('def restore_reset_touch_input(name):')
restore_end = reset_source.index('\ndef initialize_reset_phone(', restore_start)
restore_block = reset_source[restore_start:restore_end]
assert "if touch_backend_for(name) != 'uinput':" in restore_block
assert "reset_command(['systemctl', 'restart', unit], timeout=180)" in restore_block
assert "settings', 'get', 'secure', 'default_input_method'" in restore_block
assert "com.sohu.inputmethod.sogou/.SogouIME" in restore_block
init_block = reset_source[restore_end:reset_source.index('\ndef setup_blocker(', restore_end)]
assert "reset_command(cmd + ['input', 'keyevent', '224'])" in init_block
assert init_block.rindex('    restore_reset_touch_input(name)\n') > init_block.index("reset_command(cmd + ['input', 'keyevent', '224'])")
print('MIUI14_PROPS_REGRESSION_OK')
