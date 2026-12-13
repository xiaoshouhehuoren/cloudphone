data = open('/srv/vmdata/wx4/property/persistent_properties', 'rb').read()
print('len', len(data))
print('head', data[:16].hex())
import re
print('ascii-ish:', re.findall(rb'[ -~]{3,}', data))
print('--- hex')
print(data.hex())
