import subprocess
def sh(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return ((p.stdout or '') + (p.stderr or '')).strip()
print(sh(['docker', 'exec', 'wx4', 'screencap', '-p', '/data/local/tmp/s4.png']))
print(sh(['docker', 'cp', 'wx4:/data/local/tmp/s4.png', '/tmp/wx4_seeded.png']))
print(sh(['sh', '-c', "docker exec wx4 logcat -d -b crash 2>/dev/null | tail -3"]))
print(sh(['ls', '-l', '/tmp/wx4_seeded.png']))
