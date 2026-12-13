import subprocess, json, urllib.request, time
tok = open('/etc/g98/cloudphone.token').read().strip()
H = {'Cookie': 'g98k=' + tok}
def get(u):
    with urllib.request.urlopen(urllib.request.Request(u, headers=H), timeout=30) as r:
        return json.load(r)
for i in range(12):
    d = get('http://127.0.0.1:8099/api/snapshot')
    rows = d.get('rows') or []
    if rows and any((r.get('delivery') is not None) for r in rows):
        break
    time.sleep(5)
print('rows', len(rows), 'wait', i)
for r in rows:
    print(' ', r['name'], r.get('state'), 'cid=' + str(r.get('container_id'))[:12], 'delivery=' + repr(r.get('delivery')))
p = get('http://127.0.0.1:8099/api/phone-setup')
for s in p.get('slots') or []:
    print(' slot', s['name'], s.get('status'), 'delivery=' + repr(s.get('delivery')))
