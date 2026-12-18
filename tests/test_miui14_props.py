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
print('MIUI14_PROPS_REGRESSION_OK')
