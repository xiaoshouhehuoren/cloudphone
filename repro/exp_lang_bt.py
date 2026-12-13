import subprocess, time
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()

def field(num, payload):
    return bytes([(num << 3) | 2, len(payload)]) + payload

def prop(k, v):
    return field(1, k.encode()) + field(2, v.encode())

seed = field(1, prop('persist.sys.locale', 'zh-CN')) + field(1, prop('persist.sys.timezone', 'Asia/Shanghai'))
print('seed_bytes', len(seed), seed.hex())

print('bt_off', sh(['docker', 'exec', 'wx4', 'settings', 'put', 'global', 'bluetooth_on', '0']))
print('bt_disable', sh(['docker', 'exec', 'wx4', 'pm', 'disable-user', '--user', '0', 'com.android.bluetooth']))
print('bt_check', sh(['docker', 'exec', 'wx4', 'pm', 'list', 'packages', '-d', 'com.android.bluetooth']))

d = '/srv/vmdata/wx4/property'
print('backup', sh(['cp', '-a', d, '/tmp/wx4-property-backup']))
print('rm', sh(['rm', '-rf', d]))
import os
os.makedirs(d, mode=0o700)
with open(d + '/persistent_properties', 'wb') as f:
    f.write(seed)
os.chmod(d + '/persistent_properties', 0o600)
os.chmod(d, 0o700)
print('seeded', sh(['ls', '-la', d]))
print('restart', sh(['docker', 'restart', 'wx4']))
