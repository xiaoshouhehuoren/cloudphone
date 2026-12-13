import subprocess, time
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()
print('before persist.sys.locale', sh(['docker', 'exec', 'wx4', 'getprop', 'persist.sys.locale']))
print('before i18n settings', sh(['docker', 'exec', 'wx4', 'settings', 'get', 'system', 'system_locales']))
print('users', sh(['docker', 'exec', 'wx4', 'sh', '-c', 'ls /data/system/users/ 2>/dev/null']))
print('propfile', sh(['sh', '-c', 'ls -l /srv/vmdata/wx4/property/ 2>/dev/null | head']))
print('restart', sh(['docker', 'restart', 'wx4']))
for i in range(40):
    b = sh(['docker', 'exec', 'wx4', 'getprop', 'sys.boot_completed'])
    if b == '1':
        break
    time.sleep(3)
print('boot', b, 'waited', i * 3)
time.sleep(5)
print('after persist.sys.locale', sh(['docker', 'exec', 'wx4', 'getprop', 'persist.sys.locale']))
print('after i18n settings', sh(['docker', 'exec', 'wx4', 'settings', 'get', 'system', 'system_locales']))
sh(['docker', 'exec', 'wx4', 'screencap', '-p', '/data/local/tmp/s2.png'])
sh(['docker', 'cp', 'wx4:/data/local/tmp/s2.png', '/tmp/wx4_after.png'])
print('shot', sh(['ls', '-l', '/tmp/wx4_after.png']))
