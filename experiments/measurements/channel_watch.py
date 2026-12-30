from experiments.legacy.modes import Lab,PORTS,expected
import time,json,numpy as np
from pathlib import Path
from datetime import datetime
assert PORTS==['COM13','COM9','COM8']
p=Path('runs/watch1217_full')
p.mkdir()
lab=Lab()
fmt,size=expected(4,0)
now=time.monotonic
try:
    initial={PORTS[i]:lab.cmd(i,'INFO') for i in [2,0,1]}
    last=json.loads(Path('runs/s31boot1217/S3c/summary.json').read_text())[-1]['settings']['2'][-1]
    print(initial,'previous',last)
    (p/'initial.json').write_text(json.dumps(initial))
    order=[1,6,11,1,11,6,11,6,1,6,1,11]
    start=now()
    for j,ch in enumerate(order*25):
        time.sleep(max(0,start+j*2-now()))
        state=lab.config(2,ch,4,0,10000)
        assert all(not a[1] and a[2]==ch and a[3]==0 for a in state.values()),state
        frames=[[],[]]
        stamp=datetime.now().astimezone().isoformat()
        t=now()-start
        ms=1800 if j<299 else max(100,int((600-t)*1000))
        assert not lab.cmd(2,f'RUN {ms}')[1]
        end=start+t+ms/1000+.065
        while now()<end:
            for i in lab.rx:frames[i].extend(lab.read(i,with_noise=True))
            time.sleep(.002)
        stop=lab.cmd(2,'STOP')
        good=[{r[:2]:r for r in rows if r[2]==fmt and r[3] in (size,size+2) and r[4]==ch and not r[7]} for rows in frames]
        keys=sorted(good[0].keys() & good[1].keys())
        info=dict(j=j,ch=ch,prev=order[(j-1)%len(order)] if j else initial['COM8'][2],time=stamp,t=t,ms=ms,sent=stop[4],fail=stop[5],valid=list(map(len,good)),paired=len(keys),crc=lab.crc.copy(),settings=state)
        if keys:
            qi=np.array([[np.frombuffer(d[k][8][:size],np.int8).reshape(-1,2) for k in keys] for d in good])
            def field(v):return np.array([[d[k][v] if d[k][v]!=None else -128 for k in keys] for d in good])
            np.savez(p/f'{j:03}.npz',qi=qi,keys=keys,rssi=field(6),noise=field(10),drops=field(9))
        with (p/'blocks.jsonl').open('a') as f:print(json.dumps(info),file=f)
        if j%30==0 or j==299:print(j,ch,round(t,2),stop[4],len(keys),lab.crc)
finally:
    try:
        if 2 in lab.ports:lab.cmd(2,'STOP')
    finally:lab.close()
