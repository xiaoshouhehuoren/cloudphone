import subprocess, time
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()
print(sh(['docker', 'exec', 'wx4', 'input', 'keyevent', '4']))
time.sleep(1)
print(sh(['docker', 'exec', 'wx4', 'sh', '-c', 'dumpsys window | grep -E "mCurrentFocus|mFocusedApp" | head -3']))
print('boot', sh(['docker', 'exec', 'wx4', 'getprop', 'sys.boot_completed']))
print('locale', sh(['docker', 'exec', 'wx4', 'getprop', 'persist.sys.locale']))
print('settings', sh(['docker', 'exec', 'wx4', 'settings', 'get', 'system', 'system_locales']))
sh(['docker', 'exec', 'wx4', 'screencap', '-p', '/data/local/tmp/s3.png'])
sh(['docker', 'cp', 'wx4:/data/local/tmp/s3.png', '/tmp/wx4_after2.png'])
print('ok')
