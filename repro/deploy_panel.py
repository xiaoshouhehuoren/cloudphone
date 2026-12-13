import subprocess, json, urllib.request, time, os, shutil
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return (p.stdout or '') + (p.stderr or '')
print('compile', sh(['python3', '-m', 'py_compile', '/root/console3.py.new3']))
ts = time.strftime('%Y%m%d%H%M%S')
bak = '/root/g98-setup-v3/backup'
os.makedirs(bak, exist_ok=True)
for src, dst in (('/root/console3.py', 'console3.py.' + ts), ('/root/phone_setup.html', 'phone_setup.html.' + ts)):
    if os.path.exists(src):
        shutil.copy2(src, os.path.join(bak, dst))
shutil.move('/root/console3.py.new3', '/root/console3.py')
shutil.move('/root/phone_setup.html.new3', '/root/phone_setup.html')
print('swapped', os.path.getsize('/root/console3.py'), os.path.getsize('/root/phone_setup.html'))
print('restart', sh(['systemctl', 'restart', 'g98-dashboard']))
time.sleep(6)
print('active', sh(['systemctl', 'is-active', 'g98-dashboard']).strip())
tok = open('/etc/g98/cloudphone.token').read().strip()
H = {'Cookie': 'g98k=' + tok}
def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=30) as r:
        return r.status, json.load(r)
for url in ('http://127.0.0.1:8099/', 'https://127.0.0.1:8443/'):
    p = subprocess.run(['curl', '-sk', '-o', '/dev/null', '-w', '%{http_code}', url], capture_output=True, text=True)
    print(url, p.stdout)
st, d = get('http://127.0.0.1:8099/api/snapshot')
print('snapshot', st)
for r in d.get('rows') or []:
    print(' ', r['name'], r.get('state'), 'delivery=' + repr(r.get('delivery')))
print('resets', json.dumps(d.get('resets'), ensure_ascii=False)[:300])
st2, p2 = get('http://127.0.0.1:8099/api/phone-setup')
print('phone-setup', st2)
for s in p2.get('slots') or []:
    print(' ', s['name'], s.get('status'), 'delivery=' + repr(s.get('delivery')))
