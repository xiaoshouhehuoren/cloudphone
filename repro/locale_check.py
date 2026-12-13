import subprocess, json
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()
for k in ('wx1', 'wx4'):
    print('==', k)
    for prop in ('persist.sys.locale', 'ro.product.locale', 'ro.product.locale.language',
                 'ro.product.locale.region', 'persist.sys.language', 'persist.sys.country',
                 'ro.product.name', 'ro.product.model', 'ro.build.fingerprint'):
        print('  ', prop, '=', sh(['docker', 'exec', k, 'getprop', prop]))
    s = sh(['docker', 'exec', k, 'settings', 'get', 'system', 'system_locales'])
    print('   settings.system_locales =', s)
    print('   persist.sys.timezone =', sh(['docker', 'exec', k, 'getprop', 'persist.sys.timezone']))
