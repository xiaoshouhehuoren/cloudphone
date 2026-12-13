def field(num, payload):
    return bytes([(num << 3) | 2, len(payload)]) + payload

def prop(k, v):
    return field(1, k.encode()) + field(2, v.encode())

def encode(items):
    return b''.join(field(1, prop(k, v)) for k, v in items)

def decode(raw):
    out, i = [], 0
    while i < len(raw):
        tag = raw[i]; i += 1
        if tag != 0x0a:
            raise ValueError('unexpected outer tag %#x' % tag)
        ln = raw[i]; i += 1
        sub = raw[i:i + ln]; i += ln
        j, kv = 0, {}
        while j < len(sub):
            t = sub[j]; j += 1
            n = sub[j]; j += 1
            kv[t] = sub[j:j + n]; j += n
        out.append((kv[0x0a].decode('utf-8', 'replace'), kv.get(0x12, b'').decode('utf-8', 'replace')))
    return out

raw = open('/srv/vmdata/wx4/property/persistent_properties', 'rb').read()
items = decode(raw)
print('decoded', len(items), 'entries')
print('roundtrip_identical', encode(items) == raw)
print('keys', [k for k, v in items])
print('locale_entry', [kv for kv in items if kv[0] == 'persist.sys.locale'])
