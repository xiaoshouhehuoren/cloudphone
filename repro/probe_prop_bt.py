import subprocess
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()
print('== property dir')
print(sh(['sh', '-c', 'ls -la /srv/vmdata/wx4/property/ 2>&1 | head -40']))
print('== locale prop file')
print(sh(['sh', '-c', 'ls -l /srv/vmdata/wx4/property/persist.sys.locale 2>&1; cat /srv/vmdata/wx4/property/persist.sys.locale 2>&1']))
print('== wx1 property dir sample')
print(sh(['sh', '-c', 'ls -la /srv/vmdata/wx1/property/ 2>&1 | head -12']))
print('== bluetooth crash')
print(sh(['sh', '-c', "docker exec wx4 logcat -d -b crash 2>/dev/null | tail -40"]))
