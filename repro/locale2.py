import subprocess
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()
for k in ('wx1', 'wx4'):
    print('==', k)
    print('  global system_locales =', repr(sh(['docker', 'exec', k, 'settings', 'get', 'global', 'system_locales'])))
    print('  system system_locales =', repr(sh(['docker', 'exec', k, 'settings', 'get', 'system', 'system_locales'])))
    print('  persist.sys.locale =', repr(sh(['docker', 'exec', k, 'getprop', 'persist.sys.locale'])))
    print('  user_setup =', repr(sh(['docker', 'exec', k, 'settings', 'get', 'secure', 'user_setup_complete'])))
    print('  device_provisioned =', repr(sh(['docker', 'exec', k, 'settings', 'get', 'global', 'device_provisioned'])))
