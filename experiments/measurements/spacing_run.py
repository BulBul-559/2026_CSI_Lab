from experiments.legacy.modes import Lab,PORTS
import json,time,sys,numpy as np
from urllib.request import Request,urlopen
from datetime import datetime
from pathlib import Path
base='http://127.0.0.1:8770/api/'
def post(path):
    return urlopen(Request(base+path,data=b'',headers={'Origin':base[:-5]}),timeout=5).read()
state=json.loads(post('frame').split(b'\n',1)[0])
cfg=state['settings']
assert cfg==[2,11,4,0,10000],cfg
dest=Path('runs')/('spacing-'+sys.argv[1])
dest.mkdir()
lab=Lab()
data=[[],[]]
meta=dict(settings=cfg,placement=sys.argv[2],order=PORTS[:2])
try:
    post('pause')
    time.sleep(.55)
    meta['initial']=lab.config(*cfg)
    assert not any(s[1] for s in meta['initial'].values())
    meta['start']=datetime.now().astimezone().isoformat()
    start=time.monotonic()
    renew=start
    while time.monotonic()-start<30:
        if time.monotonic()>=renew:
            assert lab.cmd(2,'RUN 4000')[1]==0
            renew+=2
        for i in lab.rx:data[i].extend(lab.read(i))
        time.sleep(.002)
    meta['stop']=lab.cmd(2,'STOP')
    meta['seconds']=time.monotonic()-start
    time.sleep(.08)
    for i in lab.rx:data[i].extend(lab.read(i))
    meta['crc']=lab.crc
finally:
    lab.close()
    if not state['paused']:post('start?src=2&ch=11&phy=4&force=0&period=10000')
valid=[]
for i,rows in enumerate(data):
    valid.append({r[:2]:r for r in rows if r[2:5]==(4,490,11) and not r[7]})
    np.savez(dest/f'rx{i+1}.npz',header=np.array([r[:8]+r[9:] for r in rows]),qi=np.frombuffer(b''.join(r[8] for r in rows),np.int8))
keys=sorted(valid[0].keys()&valid[1].keys())
qi=np.array([[np.frombuffer(d[k][8],np.int8).reshape(245,2) for k in keys] for d in valid])
rss=np.array([[d[k][6] for k in keys] for d in valid])
np.savez_compressed(dest/'paired.npz',seq=np.array(keys)[:,0],tx_us=np.array(keys)[:,1],qi=qi,rssi=rss)
meta.update(received=list(map(len,data)),valid=list(map(len,valid)),paired=len(keys),drops=[r[-1][-1] for r in data],rssi=np.median(rss,axis=1).tolist())
(dest/'session.json').write_text(json.dumps(meta,indent=2))
print(meta)
