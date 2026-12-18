#!/usr/bin/env python3
"""Wi-Fi 冷启动修复的离线回归测试（不需要板子）。

覆盖 2026-12-18 G98 自动冷启动时发现的两处回归：
  1. g98-wifi-ap.sh 在 set -o pipefail 下，空 hwsim glob 不能让 CUR_RADIOS 计算失败。
  2. g98-wifi-attach.sh 只在本次确实注入无线口时重启 wificond，且重启发生在
     连接/设置 Wi-Fi 之前。
"""
import os
import re
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
AP = os.path.join(ROOT, 'host', 'g98-wifi-ap.sh')
ATTACH = os.path.join(ROOT, 'host', 'g98-wifi-attach.sh')


def read(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()


def main():
    failures = []

    def check(cond, label):
        print(('ok   ' if cond else 'FAIL ') + label)
        if not cond:
            failures.append(label)

    for script in (AP, ATTACH):
        rc = subprocess.run(['bash', '-n', script], capture_output=True)
        check(rc.returncode == 0, os.path.basename(script) + ' bash -n')

    # shell 续行符会让赋值跨两行，先合并再提取，避免测试被排版变动误伤。
    ap_body = read(AP).replace('\\\n', ' ')
    match = re.search(r'^CUR_RADIOS=(\$\(.*\))$', ap_body, re.M)
    check(match is not None, 'g98-wifi-ap.sh defines CUR_RADIOS with command substitution')
    if match:
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, 'ieee80211')
            expr = match.group(1).replace('/sys/kernel/debug/ieee80211', base)
            probe = 'set -o pipefail; CUR_RADIOS=' + expr + '; printf "%s" "$CUR_RADIOS"'
            empty = subprocess.run(['bash', '-c', probe], capture_output=True, text=True)
            check(empty.returncode == 0, 'empty hwsim glob does not trip pipefail')
            check(empty.stdout.strip() == '0', 'empty hwsim glob counts as 0 radios')

            for phy in ('phy0', 'phy1'):
                os.makedirs(os.path.join(base, phy, 'hwsim'))
            present = subprocess.run(['bash', '-c', probe], capture_output=True, text=True)
            check(present.returncode == 0, 'populated hwsim glob still succeeds')
            check(present.stdout.strip() == '2', 'populated hwsim glob keeps real radio count')

    attach_body = read(ATTACH)
    check('INJECTED=0' in attach_body, 'attach initializes INJECTED=0 before phy claim')
    claim = attach_body.find('if [ -z "$WANT" ]; then')
    injected_set = attach_body.find('INJECTED=1', claim)
    adopt_existing = attach_body.find('WANT=$(ct_ifaces | head -n1)', attach_body.find('elif [ -n "$WANT" ]'))
    check(claim >= 0, 'attach has the no-existing-wlan0 phy adoption branch')
    check(injected_set > claim, 'attach marks INJECTED=1 only in the adoption branch')
    # INJECTED=1 应在该分支内（下一个分支的 WANT=$(...). 简化校验：位于函数结尾/全局之前。
    check(injected_set != -1 and injected_set < attach_body.find('if [ -n "$WANT" ] && [ "$WANT" != "wlan0" ]; then'),
          'INJECTED=1 stays inside the adoption branch')
    check(adopt_existing == -1 or adopt_existing < claim or adopt_existing > injected_set,
          'no stray duplicate adoption branch')

    restart_guard = attach_body.find('if [ "$INJECTED" = "1" ]; then')
    restart = attach_body.find('setprop ctl.restart wificond', restart_guard)
    boot_check = attach_body.find('BOOT=$(docker exec "$C" getprop sys.boot_completed')
    connect_step = attach_body.find('# 5) 若尚未连上目标 SSID')
    status_check = attach_body.find('getprop init.svc.wificond')
    check(boot_check >= 0 and restart_guard > boot_check, 'attach waits for boot_completed before wificond restart')
    check(restart > restart_guard, 'attach restarts wificond only when INJECTED=1')
    check(connect_step > restart > 0, 'wificond restart happens before Wi-Fi connection step')
    check(status_check > restart, 'attach waits for wificond to be running')
    check(attach_body.count('setprop ctl.restart wificond') == 1, 'single conditional wificond restart')

    if failures:
        print('\n%d FAILURES' % len(failures))
        return 1
    print('\nWIFI_BOOT_RECOVERY_TEST_OK')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
