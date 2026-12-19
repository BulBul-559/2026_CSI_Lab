"""Run once per lab before building all boards. Never distribute the header."""
from pathlib import Path
import secrets

path = Path(__file__).parent / 'main' / 'lab_keys.h'
if not path.exists():
    with path.open('x') as f:
        for name in ['pmk', 'lmk']:
            f.write('static const uint8_t '+name+'[16]={'+','.join(map(str,secrets.token_bytes(16)))+'};\n')
eth=path.with_name('ether_key.h')
if not eth.exists():
    with eth.open('x') as f:
        f.write('#define CSI_ETH_KEY "'+secrets.token_hex(16)+'"\n')
