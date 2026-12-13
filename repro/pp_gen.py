
def field(num, payload):
    tag = (num << 3) | 2
    return bytes([tag, len(payload)]) + payload
def prop(k, v):
    return field(1, k.encode()) + field(2, v.encode())
body = prop('persist.sys.locale', 'zh-CN') + prop('persist.sys.timezone', 'Asia/Shanghai')
msg = field(1, body)
print(msg.hex())
print(len(msg))
