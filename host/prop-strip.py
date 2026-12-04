#!/usr/bin/env python3
"""Remove persistent properties whose NAME contains a marker substring.

Android stores persist.* values in /data/property/persistent_properties, a protobuf:

    message PersistentProperties { repeated PropertyEntry properties = 1; }
    message PropertyEntry { string name = 1; string value = 2; }

init loads this whole file at boot. Deleting /data/property/<key> therefore does
nothing once the value has been folded in, and `setprop <key> ""` still leaves the
key itself in `getprop` -- which is exactly what a leak-word scan matches on.

Usage: prop-strip.py <persistent_properties> <marker> [--dry-run]
Stop the container first: the property service rewrites this file on exit.
"""
import sys


def varint(buf, i):
    shift = 0
    val = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, i
        shift += 7


def read_len(buf, i):
    n, i = varint(buf, i)
    return buf[i:i + n], i + n


def encode_len(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def main():
    path = sys.argv[1]
    marker = sys.argv[2].lower()
    dry = '--dry-run' in sys.argv
    data = open(path, 'rb').read()
    out = bytearray()
    i = 0
    dropped = []
    kept = 0
    while i < len(data):
        if data[i] != 0x0A:
            raise SystemExit('unexpected tag 0x%02x at offset %d' % (data[i], i))
        i += 1
        entry, i = read_len(data, i)
        j = 0
        name = b''
        if entry and entry[0] == 0x0A:
            j = 1
            name, j = read_len(entry, j)
        nm = name.decode('utf-8', 'replace')
        if marker in nm.lower():
            dropped.append(nm)
            continue
        kept += 1
        out.append(0x0A)
        out += encode_len(len(entry))
        out += entry
    print('kept=%d dropped=%d %s' % (kept, len(dropped), ','.join(dropped)))
    if dropped and not dry:
        with open(path + '.bak', 'wb') as f:
            f.write(data)
        with open(path, 'wb') as f:
            f.write(bytes(out))
        print('rewritten %s (%d -> %d bytes)' % (path, len(data), len(out)))
    elif dry:
        print('dry-run, file untouched')
    return 0


if __name__ == '__main__':
    sys.exit(main())
