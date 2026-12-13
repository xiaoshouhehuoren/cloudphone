import subprocess, os, time
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return (p.stdout or '') + (p.stderr or '')
p = '/var/lib/g98/reset-state.json'
st = os.stat(p)
print('mtime', time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime)), 'ctime', time.strftime('%H:%M:%S', time.localtime(st.st_ctime)), 'size', st.st_size)
print('--- content')
print(open(p, encoding='utf-8').read())
print('--- actions log reset lines')
print(sh(['sh', '-c', "grep -E 'reset|wx4' /var/log/g98-actions.log | grep -E '21:4[0-9]|21:5[0-9]|22:0[0-9]|22:1[0-9]' | tail -40"]))
print('--- other ssh logins today')
print(sh(['sh', '-c', "last -n 12 2>/dev/null | head -14"]))
