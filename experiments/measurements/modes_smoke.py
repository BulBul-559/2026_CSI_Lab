"""Live test for multi_view.py. Explicitly run only with the three boards connected."""
from urllib.request import Request,urlopen
import json,time
from experiments.legacy.multi_view import ORIGIN
def call(route):
    return urlopen(Request(ORIGIN+'/api/'+route,data=b'',headers={'Origin':ORIGIN}),timeout=4).read()
try:
    for s,c,m,f,w in [(2,11,4,0,245),(0,157,3,0,57),(1,157,2,0,117),(0,11,0,1,53),(1,11,1,0,57),(0,157,4,0,245),(2,11,4,1,53)]:
        call(f'start?src={s}&ch={c}&phy={m}&force={f}&period=10000')
        time.sleep(1.1)
        for view in ['polar','iq']:
            j,p=call('frame?mode='+view+'&slope=1&paired=1').split(b'\n',1)
            meta=json.loads(j)
            print(meta['settings'],view,meta['state'],meta['error'],meta.get('paired'),len(p),flush=True)
            assert not meta['error'] and meta['settings'][:4]==[s,c,m,f]
            assert meta['paired']>5 and len(p)==w*200*(2 if c==157 else 4) and min(p)<255
finally:
    call('pause')
