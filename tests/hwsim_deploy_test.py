#!/usr/bin/env python3
"""hwsim 补丁随部署/重置流程落地的回归测试。

不需要板子。校验：
  1. deploy/hwsim 产物与 manifest 一致（大小/sha256）。
  2. install-hwsim.sh 语法与关键逻辑（校验/内核比对/备份/depmod）。
  3. 用 HWSIM_ROOT 临时根做一次真实安装 -> 校验 -> 重复安装幂等。
  4. 部署/恢复/重置三处接线都在：install.sh、恢复包、console3.board.py。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HWSIM = os.path.join(ROOT, 'deploy', 'hwsim')


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def read(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()


def main():
    failures = []

    def check(cond, label):
        if cond:
            print('ok   ' + label)
        else:
            failures.append(label)
            print('FAIL ' + label)

    manifest = json.load(open(os.path.join(HWSIM, 'manifest.json'), encoding='utf-8'))
    art = os.path.join(HWSIM, manifest['file'])
    check(manifest['kernel'] == '6.18.48-ophub-g98', 'manifest kernel')
    check(manifest['relpath'].endswith('mac80211_hwsim.ko'), 'manifest relpath')
    check(os.path.isfile(art), 'artifact exists')
    check(os.path.getsize(art) == manifest['size'], 'artifact size matches manifest')
    check(sha256(art) == manifest['sha256'], 'artifact sha256 matches manifest')
    check(manifest.get('patch', '').endswith('mac80211_hwsim-platform-parent.patch'), 'manifest points at patch')

    inst = os.path.join(HWSIM, 'install-hwsim.sh')
    body = read(inst)
    for needle in ('sha256sum', 'uname -r', 'depmod', 'mtk_wifi/', '/sys/devices/platform/',
                   'g98-wifi-detach.sh', 'HWSIM_ROOT'):
        check(needle in body, 'install-hwsim.sh contains ' + needle)
    rc = subprocess.run(['bash', '-n', inst], capture_output=True)
    check(rc.returncode == 0, 'install-hwsim.sh bash -n')

    # 真实安装到临时根，两遍：--check 前应失败，安装后通过，且重复安装不改内容。
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, HWSIM_ROOT=tmp)
        before = subprocess.run(['bash', inst, '--check'], env=env, capture_output=True)
        check(before.returncode != 0, '--check fails before install')
        first = subprocess.run(['bash', inst, '--install'], env=env, capture_output=True)
        check(first.returncode == 0, '--install succeeds')
        dest = os.path.join(tmp, 'lib/modules', manifest['kernel'], 'kernel', manifest['relpath'])
        check(os.path.isfile(dest), 'installed file exists')
        check(sha256(dest) == manifest['sha256'], 'installed sha256')
        after = subprocess.run(['bash', inst, '--check'], env=env, capture_output=True)
        check(after.returncode == 0, '--check passes after install')
        mtime = os.stat(dest).st_mtime_ns
        again = subprocess.run(['bash', inst, '--install'], env=env, capture_output=True)
        check(again.returncode == 0, 'second --install idempotent')
        check(os.stat(dest).st_mtime_ns == mtime, 'second --install left file untouched')

    deploy = read(os.path.join(ROOT, 'deploy', 'install.sh'))
    check('/root/g98-hwsim' in deploy, 'install.sh installs /root/g98-hwsim')
    check('install-hwsim.sh --install' in deploy, 'install.sh runs install-hwsim.sh --install')
    check(deploy.index('install-hwsim.sh --install') > deploy.index('/root/console3.py'),
          'hwsim install happens after host helpers')

    bundle = read(os.path.join(ROOT, 'deploy', 'g98_make_recovery_bundle.sh'))
    check('g98-hwsim' in bundle, 'recovery bundle carries g98-hwsim')

    board = read(os.path.join(ROOT, 'host', 'console3.board.py'))
    check('def hwsim_state(' in board, 'board defines hwsim_state')
    check('def verify_wifi_phy(' in board, 'board defines verify_wifi_phy')
    check("HWSIM_DIR = '/root/g98-hwsim'" in board, 'board HWSIM_DIR')
    reset_at = board.index('def factory_reset(')
    guard = board.index('hwsim_state()', reset_at)
    rootfs = board.index("Path('/srv/rootfs', name, 'rootfs.ext4')", reset_at)
    check(guard < rootfs, 'hwsim preflight runs before touching data')
    init_at = board.index('def initialize_reset_phone(')
    check(board.index('verify_wifi_phy(name)', init_at) > board.index('restore_net_for(name)', init_at),
          'verify_wifi_phy runs after restore_net_for')

    if failures:
        print('\n%d FAILURES' % len(failures))
        return 1
    print('\nHWSIM_DEPLOY_TEST_OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
