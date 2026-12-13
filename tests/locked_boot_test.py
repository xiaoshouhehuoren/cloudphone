"""Offline regression checks. No Docker, devices or privileges required."""
import subprocess as sp
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
host = ROOT / 'host'
stage = host / 'l23-stage2'
launch = (ROOT / 'build/wx-start.sh').read_text()
assert launch == (host / 'v4l2-hardening/wx-start.deployed.sh').read_text()
assert (ROOT / 'build/g98-wx@.service').read_bytes() == (ROOT / 'deploy/systemd/g98-wx@.service').read_bytes()
for f in [ROOT / 'build/wx-start.sh', ROOT / 'deploy/install.sh', host / 'phase3-migrate-one.sh',
          host / 'l23-apply-one.sh', *stage.glob('*.sh'), ROOT / 'build/vendor-hw/mtk-sensors-hal']:
    sp.run(['bash', '-n', f], check=True)

check = launch.split("cat /proc/1/mountinfo | awk '", 1)[1].split("'; then", 1)[0]
root = '353 352 7:0 / / ro,noatime - ext4 /dev/loop0 ro\n'
apex = [f'1 2 7:{i} / /system/apex/mod{i} ro,nodev - ext4 /dev/loop{i} ro\n' for i in range(1, 14)]
for mount, rows, ok in [(root, apex, True), (root.replace('ro,', 'rw,'), apex, False),
                        (root, apex[:-1], False), (root, apex[:-1]+apex[:1], False),
                        ('', apex, False), (root.replace('7:', '8:'), apex, False)]:
    result = sp.run(['awk', check], input=mount+''.join(rows), text=True)
    assert result.returncode == (0 if ok else 1)

with TemporaryDirectory() as tmp:
    policy = (stage / 'g98-load-selinux-stage2.sh').read_text()
    policy = policy.replace('/etc/g98/policy-full3.bin', tmp+'/missing').replace('/sys/fs/selinux', tmp)
    assert sp.run(['bash', '-c', policy]).returncode == 1
    for file in ('phase3-migrate-one.sh', 'l23-apply-one.sh'):
        script = (host / file).read_text()
        assert '/tmp/' not in script
        assert script.index('require_file "$f"') < script.index('docker rm')
        assert sp.run(['bash', host/file, '1'], env={'G98_BUILD_DIR': tmp, 'PATH':'/usr/bin:/bin'}).returncode == 1
    l23 = (host / 'l23-apply-one.sh').read_text()
    assert l23.index('mount -o loop,rw') < l23.index('cp -an') < l23.index('rm -f "$M/system')
    rollout = (stage / 'stage2_rollout_install.sh').read_text()
    assert 'docker cp' not in rollout and 'systemctl disable' not in rollout
    assert rollout.index('mount -o loop,rw') < rollout.index('cp -a "$RC"') < rollout.index('touch "$PATCHED"')
def body(name):
    return launch.split(name + '() {', 1)[1].split('\n}\n', 1)[0]


seed_props = body('ensure_boot_props')
bt = body('ensure_bt_disabled')
regional = body('ensure_regional_settings')
# Both helpers must be defined before the container is (re)started, because the
# seed only works while /data/property is still unread by system_server.
assert launch.index('\nensure_boot_props\n') < launch.index('docker start "$C"')
assert launch.index('\nensure_regional_settings\n') < launch.index('\nensure_bt_disabled\n')
assert 'settings put system system_locales' in regional
assert 'settings put global system_locales' not in regional
assert 'settings put global bluetooth_on 0' in bt
assert 'pm disable-user --user 0 com.android.bluetooth' in bt

with TemporaryDirectory() as tmp:
    script = ('ensure_boot_props() {' + seed_props + '\n}\nC=wx9\nG98_SERVE_ROOT=' + tmp + '\n'
              + 'ensure_boot_props\n').replace('>> /var/log/g98-wx-start.log', '>> ' + tmp + '/start.log')
    assert sp.run(['bash', '-c', script], capture_output=True).returncode == 0
    seeded = Path(tmp, 'wx9/property/persistent_properties').read_bytes()
    # 68 bytes: repeat{ 0a len { 0a klen key 12 vlen value } } in ascending order.
    assert len(seeded) == 68, len(seeded)
    assert seeded == (bytes.fromhex('0a1b0a12706572736973742e7379732e6c6f63616c6512057a682d434e')
                      + bytes.fromhex('0a250a14706572736973742e7379732e74696d657a6f6e'
                                      '65120d417369612f5368616e67686169'))
    before = seeded, Path(tmp, 'wx9/property/persistent_properties').stat().st_mtime_ns
    assert sp.run(['bash', '-c', script], capture_output=True).returncode == 0
    after = (Path(tmp, 'wx9/property/persistent_properties').read_bytes(),
             Path(tmp, 'wx9/property/persistent_properties').stat().st_mtime_ns)
    # Second start must not rewrite an instance that already carries a locale.
    assert before == after
print('LOCKED_BOOT_REGRESSION_OK')
