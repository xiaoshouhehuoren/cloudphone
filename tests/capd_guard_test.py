#!/usr/bin/env python3
"""capd.py 防反复起 screenrecord 的回归测试（不需要板子）。"""
import os, shlex, signal, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
CAPD = os.path.join(os.path.dirname(HERE), 'host', 'capd.py')

def wait_exit(proc, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return True
        time.sleep(0.1)
    return False

def main():
    failures = []
    def check(cond, label):
        if cond: print('ok   ' + label)
        else: failures.append(label); print('FAIL ' + label)

    body = open(CAPD, encoding='utf-8').read()
    check('CAPD_STALL_KILL", "200"' in body, 'default stall threshold 200s')
    check('STALL_LIMIT = int(os.environ.get("CAPD_STALL_LIMIT", "5"))' in body, 'stall limit default 5')
    check('clean_container_child' in body, 'container-side cleanup present')

    with tempfile.TemporaryDirectory() as tmp:
        marker = os.path.join(tmp, 'cleaned')
        child = os.path.join(tmp, 'child.py')
        clean = os.path.join(tmp, 'clean.py')
        open(child, 'w', encoding='utf-8').write('import sys, time\nsys.stdout.buffer.write(b"a" * 6)\nsys.stdout.buffer.flush()\ntime.sleep(30)\n')
        open(clean, 'w', encoding='utf-8').write('import sys\nopen(sys.argv[1], "a").write("x")\n')
        env = dict(os.environ, CAPD_STALL_KILL='0.6', CAPD_STALL_LIMIT='2',
                   CAPD_CMD=shlex.join([sys.executable, child]),
                   CAPD_CLEAN_CMD=shlex.join([sys.executable, clean, marker]))
        logf = os.path.join(tmp, 'stall.log')
        with open(logf, 'wb') as lf:
            p = subprocess.Popen([sys.executable, CAPD, 'wx9', '2', '1', '5'], stdout=subprocess.DEVNULL, stderr=lf, env=env)
            exited = wait_exit(p, 12)
        log = open(logf, encoding='utf-8', errors='replace').read()
        check(exited, 'capd exits after repeated stalls')
        check('consecutive silent kills, giving up' in log, 'stall limit log present')
        check(os.path.exists(marker), 'cleanup command invoked on stall')
        check(log.count('child exited') == 1 and log.count('child silent for') == 2, 'STALL_LIMIT stalls before giving up')

        marker2 = os.path.join(tmp, 'cleaned2')
        child2 = os.path.join(tmp, 'child2.py')
        open(child2, 'w', encoding='utf-8').write('import sys, time\nwhile True:\n    sys.stdout.buffer.write(b"a" * 6)\n    sys.stdout.buffer.flush()\n    time.sleep(0.05)\n')
        env2 = dict(os.environ, CAPD_STALL_KILL='0.6', CAPD_STALL_LIMIT='2',
                    CAPD_CMD=shlex.join([sys.executable, child2]),
                    CAPD_CLEAN_CMD=shlex.join([sys.executable, clean, marker2]))
        logf2 = os.path.join(tmp, 'live.log')
        with open(logf2, 'wb') as lf2:
            p2 = subprocess.Popen([sys.executable, CAPD, 'wx9', '2', '1', '5'], stdout=subprocess.DEVNULL, stderr=lf2, env=env2)
            time.sleep(1.5)
            alive = p2.poll() is None and not os.path.exists(marker2)
            p2.send_signal(signal.SIGTERM)
            stopped = wait_exit(p2, 9)
        log2 = open(logf2, encoding='utf-8', errors='replace').read()
        check(alive, 'healthy frame producer is not killed')
        check(stopped, 'capd exits on SIGTERM')
        check(os.path.exists(marker2), 'cleanup ran on stop')
        check('child silent for' not in log2, 'no stall kill for healthy producer')

    if failures:
        print('\n%d FAILURES' % len(failures)); return 1
    print('\nCAPD_GUARD_TEST_OK'); return 0

if __name__ == '__main__':
    sys.exit(main())
