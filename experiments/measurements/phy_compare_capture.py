from experiments.legacy.modes import Lab,PORTS,expected,MODES
import time,numpy as np,json,sys
from pathlib import Path
from datetime import datetime
assert PORTS==['COM13','COM9','COM8'],PORTS
root=Path(sys.argv[1])
root.mkdir()
lab=Lab()
meta=[]
try:
    initial={PORTS[i]:lab.cmd(i,'INFO') for i in [2,0,1]}
    (root/'initial.json').write_text(json.dumps(initial,indent=2))
    for port,info in initial.items():print(port,info)
    channels='--channels' in sys.argv
    orders=[[11,1,6],[6,11,1],[1,6,11]] if channels else [[0,1,4,2],[2,4,1,0],[1,2,0,4]]
    for rep,order in enumerate(orders,1):
        for case in order:
            ch,m=(case,4) if channels else (11,case)
            f=int(m==0)
            state=lab.config(2,ch,m,f,10000)
            assert all(not v[1] and v[2]==ch for v in state.values()),state
            fmt,size=expected(m,f)
            frames=[[],[]]
            stamp=datetime.now().astimezone().isoformat()
            assert not lab.cmd(2,'RUN 1800')[1]
            end=time.monotonic()+1.9
            while time.monotonic()<end:
                for i in lab.rx:frames[i].extend(lab.read(i,with_noise=True))
                time.sleep(.002)
            stop=lab.cmd(2,'STOP')
            good=[{r[:2]:r for r in rows if r[2]==fmt and r[3] in (size,size+2) and r[4]==ch and (m!=2 or r[5]==2) and not r[7]} for rows in frames]
            keys=sorted(good[0].keys() & good[1].keys())
            info=dict(rep=rep,mode=MODES[m],start=stamp,sent=stop[4],valid=list(map(len,good)),paired=len(keys),crc=lab.crc.copy(),settings=state,ports=PORTS)
            info['channel']=ch
            meta.append(info)
            (root/'summary.json').write_text(json.dumps(meta,indent=2))
            print(rep,ch,MODES[m],stop[4],info['valid'],len(keys),lab.crc)
            if not keys:continue
            qi=np.array([[np.frombuffer(d[k][8][:size],np.int8).reshape(-1,2) for k in keys] for d in good])
            assert all(len(np.unique(x,axis=0))>3 for x in qi)
            def field(j):return np.array([[d[k][j] if d[k][j]!=None else -128 for k in keys] for d in good])
            print('RSSI',np.median(field(6),axis=1),'noise',np.median(field(10),axis=1))
            np.savez_compressed(root/f'r{rep}-{case}.npz',qi=qi,keys=keys,rssi=field(6),noise=field(10),drops=field(9),length=field(3),secondary=field(5))
finally:
    try:
        if 2 in lab.ports:lab.cmd(2,'STOP')
    finally:lab.close()
