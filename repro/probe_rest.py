import subprocess, json, urllib.request
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return (p.stdout or '').strip()
tok = open('/etc/g98/cloudphone.token').read().strip()
H = {'Cookie': 'g98k=' + tok}
d = json.load(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8099/api/snapshot', headers=H), timeout=30))
rows = {r['name']: r for r in (d.get('rows') or [])}
for n in (1, 2, 3, 5):
    k = 'wx%d' % n
    r = rows.get(k) or {}
    w = r.get('wechat') or {}
    a = r.get('agent') or {}
    print('==', k, r.get('state'), 'cid=' + str(r.get('container_id'))[:12])
    print('  android_id', sh(['docker', 'exec', k, 'getprop', 'ro.serialno']))
    print('  wechat', json.dumps({kk: w.get(kk) for kk in ('package','version','logged_in')}, ensure_ascii=False))
    print('  agent', json.dumps({kk: a.get(kk) for kk in ('package','agent_version','enrolled','device_code')}, ensure_ascii=False))
    print('  pkgs', sh(['docker', 'exec', k, 'pm', 'list', 'packages', '-3']).replace('\n', ' '))
    print('  data_mb', sh(['sh', '-c', "du -sm /srv/vmdata/%s 2>/dev/null | cut -f1" % k]))
