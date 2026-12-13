import subprocess, json, urllib.request, os, time
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()
starts = {}
for n in (1, 2, 3, 4, 5):
    starts['wx%d' % n] = sh(['docker', 'inspect', '-f', '{{.State.StartedAt}}', 'wx%d' % n])
print('baseline', json.dumps(starts))
p = '/var/lib/g98/reset-state.json'
if os.path.exists(p):
    with open(p, 'rb') as f:
        raw = f.read()
    with open('/root/g98-setup-v3/backup/reset-state.seeded.json', 'wb') as f:
        f.write(raw)
    os.remove(p)
    print('removed seeded file, backup kept, was_bytes', len(raw))
print('exists_after_remove', os.path.exists(p))
print('restart', sh(['systemctl', 'restart', 'g98-dashboard']))
time.sleep(8)
print('active', sh(['systemctl', 'is-active', 'g98-dashboard']))
tok = open('/etc/g98/cloudphone.token').read().strip()
H = {'Cookie': 'g98k=' + tok}
for i in range(12):
    d = json.load(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8099/api/snapshot', headers=H), timeout=30))
    rows = d.get('rows') or []
    if rows:
        break
    time.sleep(5)
print('rows', len(rows))
for r in rows:
    print(' ', r['name'], r.get('state'), 'delivery=' + repr(r.get('delivery')))
print('resets', json.dumps(d.get('resets'), ensure_ascii=False))
print('state_file_exists', os.path.exists(p))
for url in ('http://127.0.0.1:8099/', 'https://127.0.0.1:8443/'):
    code = subprocess.run(['curl', '-sk', '-o', '/dev/null', '-w', '%{http_code}', url], capture_output=True, text=True).stdout
    print(url, code)
after = {}
for n in (1, 2, 3, 4, 5):
    after['wx%d' % n] = sh(['docker', 'inspect', '-f', '{{.State.StartedAt}}', 'wx%d' % n])
print('unchanged', starts == after)
