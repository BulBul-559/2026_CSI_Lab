"""S31 CH11, external C5s. Two reversed sweeps, then restore web settings."""
from experiments.legacy.modes import Lab, PORTS, expected
from pathlib import Path
import time, json, numpy as np
from datetime import datetime
from urllib.request import Request,urlopen

url='http://127.0.0.1:8770'
def post(path):
    return urlopen(Request(url+'/api/'+path,data=b'',headers={'Origin':url}),timeout=5).read()

def capture(lab,mode,path):
    cfg=(2,11,mode,int(mode==0),10000)
    states=lab.config(*cfg)
    if any(s[1] for s in states.values()):raise RuntimeError(states)
    fmt,n=expected(mode,cfg[3])
    data=[{},{}]
    time.sleep(.1)
    start=datetime.now().astimezone().isoformat()
    if lab.cmd(2,'RUN 2500')[1]:raise RuntimeError('RUN')
    end=time.monotonic()+2.65
    while time.monotonic()<end:
        for i in lab.rx:
            for row in lab.read(i,with_noise=True):
                seq,t,f,size,ch,sec,rssi,bad,raw,drop,nf=row
                if (f,size,ch,bad)==(fmt,n,11,0) and (mode!=2 or sec==2):
                    data[i][seq,t]=(raw,rssi,nf,drop,sec)
        time.sleep(.002)
    stop=lab.cmd(2,'STOP')
    keys=sorted(data[0].keys()&data[1].keys())
    meta=dict(start=start,settings=cfg,order=PORTS[:2],sent=stop[4],valid=list(map(len,data)),paired=len(keys),crc=lab.crc.copy(),states=states)
    if keys:
        rows=[[r[key] for key in keys] for r in data]
        qi=np.array([[np.frombuffer(x[0],np.int8).reshape(-1,2) for x in rr] for rr in rows])
        info=np.array([[x[1:] for x in rr] for rr in rows],dtype=np.int64)
        meta.update(unique=[len(np.unique(a,axis=0)) for a in qi],rssi=np.median(info[:,:,0],axis=1).tolist(),drop=info[:,-1,2].tolist())
        np.savez_compressed(path,qi=qi,ids=keys,rssi=info[:,:,0],noise=info[:,:,1],secondary=info[:,:,3])
    path.with_suffix('.json').write_text(json.dumps(meta,indent=2))
    print(path,meta['sent'],len(keys),meta.get('rssi'),meta.get('unique'),flush=True)
if __name__=='__main__':
    state=json.loads(post('frame').split(b'\n',1)[0])
    s,c,m,f,p=state['settings']
    assert PORTS==['COM13','COM9','COM8']
    out=Path('runs')/datetime.now().strftime('phy-compare-%Y%m%d-%H%M%S')
    out.mkdir()
    (out/'notes.txt').write_text('S31 to COM13 approx 10 cm partially obstructed. COM13 to COM9 approx 1.5 m. Original settings '+str(state['settings']))
    lab=Lab()
    try:
        post('pause')
        time.sleep(.7)
        for idx,mode in enumerate([0,1,2,4,4,2,1,0]):
            capture(lab,mode,out/f'{idx//4}-{mode}.npz')
    finally:
        lab.close()
        if not state['paused']:post(f'start?src={s}&ch={c}&phy={m}&force={f}&period={p}')
