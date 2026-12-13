import subprocess
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()
print('== locale cmd help')
print(sh(['docker', 'exec', 'wx4', 'cmd', 'locale'])[:1200])
print('== abort message')
print(sh(['sh', '-c', "docker exec wx4 logcat -d -b crash 2>/dev/null | grep -E 'Abort message|Fatal signal|Process:' | tail -8"]))
print('== bt crash count per slot')
for k in ('wx1', 'wx2', 'wx3', 'wx4', 'wx5'):
    n = sh(['sh', '-c', "docker exec %s logcat -d -b crash 2>/dev/null | grep -c 'libbluetooth_jni'" % k])
    print(' ', k, n)
