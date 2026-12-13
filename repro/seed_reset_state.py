import json, os, time
os.makedirs('/var/lib/g98', mode=0o755, exist_ok=True)
state = {'wx4': {'state': 'done',
                 'message': '深度清理 · 初始化完成，请核对后台解绑后再分配，Agent 需重新注册。',
                 'code': '7a1e6750b81a', 'ts': 1797170717.68}}
tmp = '/var/lib/g98/reset-state.json.tmp'
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(state, f, ensure_ascii=False)
os.replace(tmp, '/var/lib/g98/reset-state.json')
print(open('/var/lib/g98/reset-state.json', encoding='utf-8').read())
