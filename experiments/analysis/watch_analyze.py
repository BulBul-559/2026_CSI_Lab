"""Offline summary for the alternating HE20 capture. Safe to rerun during capture."""
import numpy as np, csv,json,hashlib
from pathlib import Path
p=Path('runs/watch1217_full')
ref=Path('runs/positions1217/COM13.csv')
assert hashlib.sha256(ref.read_bytes()).hexdigest()=='d406df8ae13139782da3faa60858bd04dcb4a34f4a5e76b8ac08202dae92939d'
k,x,t,*_=np.loadtxt(ref,delimiter=',',skiprows=1).T
mask=(k+122).astype(int)
blocks=[json.loads(s) for s in (p/'blocks.jsonl').read_text().splitlines() if s.endswith('}')]
def rms(a):return np.sqrt(np.mean(a*a,axis=-1))
def corr(a,b):
    if min(np.ptp(a),np.ptp(b))<1e-6:return np.nan
    return np.corrcoef(a,b)[0,1]
def save(name,rows):
    with (p/name).open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,list(rows[0]));w.writeheader();w.writerows(rows)
ports=['COM13','COM9']
chs=[1,6,11]
def run():
    rows=[];phase=[];amp=[]
    print('blocks',len(blocks),'seconds',round(blocks[-1]['t']+blocks[-1]['ms']/1000,2))
    for m in blocks:
        j=m['j']
        if not m['paired']:continue
        with np.load(p/f'{j:03}.npz') as d:
            q=d['qi'][:,:,mask]
            h=q[...,1]+1j*q[...,0]
            valid=(h!=0).all(axis=(0,2))
            if not valid.any():continue
            h=h[:,valid]
            u=np.unwrap(np.angle(h),axis=-1)
            z=np.rad2deg(u-u.mean(-1,keepdims=True)-(u@k/(k@k))[...,None]*k)
            a=20*np.log10(abs(h))
            a-=a.mean(-1,keepdims=True)
            f=np.median(z,axis=1)
            y=np.median(a,axis=1)
            for i,port in enumerate(ports):
                phase.append(f[i]);amp.append(y[i])
                trace=rms(z[i]-t)
                v=rms(z[i]-f[i])
                stats=dict(j=j,ch=m['ch'],prev=m['prev'],port=port,sec=m['t']+m['ms']/2000,clock=m['time'],sent=m['sent'],fail=m['fail'],received=m['valid'][i],paired=m['paired'],used=len(trace),crc=m['crc'][str(i)],drops=int(d['drops'][i].max()),rssi=np.median(d['rssi'][i,valid]),noise=np.median(d['noise'][i,valid]),txT=m['settings']['2'][7]/1000,rxT=m['settings'][str(i)][7]/1000,
                    fixed=rms(f[i]-t),within=np.median(v),within95=np.percentile(v,95),start=np.median(trace[:10]),end=np.median(trace[-10:]),amp_span=np.ptp(y[i]),amp_min=y[i].min(),min_k=k[y[i].argmin()],edge_phase=rms((f[i]-t)[abs(k)<=96]),jumps=np.mean(np.max(abs(np.diff(u[i],axis=1)),axis=1)>2.8),clip=np.mean(np.any((q[i,valid]==127)|(q[i,valid]==-128),axis=(1,2))))
                early=np.median(z[i,:10],axis=0)
                late=np.median(z[i,-10:],axis=0)
                even=np.median(z[i,::2],axis=0)
                odd=np.median(z[i,1::2],axis=0)
                stats.update(split_deg=rms(odd-even),early_late_deg=rms(early-late),
                    half_deg=rms(np.median(z[i,:len(v)//2],axis=0)-np.median(z[i,len(v)//2:],axis=0)),
                    mid_deg=rms(np.median(z[i,10:20],axis=0)-np.median(z[i,20:30],axis=0)),
                    first_deg=rms(early-np.median(z[i,10:20],axis=0)),
                    late_deg=rms(late-np.median(z[i,-20:-10],axis=0)),
                    amp_split=rms(np.median(a[i,::2],axis=0)-np.median(a[i,1::2],axis=0)),
                    noise95=np.percentile(d['noise'][i,valid],95),rssi5=np.percentile(d['rssi'][i,valid],5),
                    rssi95=np.percentile(d['rssi'][i,valid],95))
                rows.append(stats)
    phase=np.array(phase);amp=np.array(amp)
    result=[]
    for port in ports:
        for c in chs:
            ids=[j for j,b in enumerate(rows) if b['port']==port and b['ch']==c]
            if not ids:continue
            z=phase[ids];a=amp[ids]
            for j,v,w in zip(ids,rms(z-np.median(z,0)),rms(a-np.median(a,0))):
                rows[j].update(time_dev=v,amp_dev=w)
            def g(key):return np.array([rows[j][key] for j in ids],float)
            s=dict(port=port,ch=c,n=len(z),sent=g('sent').sum(),received=g('received').sum(),used=g('used').sum(),crc=g('crc').sum(),drops=g('drops').sum(),fixed_med=np.median(g('fixed')),fixed95=np.percentile(g('fixed'),95),fixed_max=max(g('fixed')),temporal_med=np.median(g('time_dev')),temporal95=np.percentile(g('time_dev'),95),step_med=np.median(rms(np.diff(z,axis=0))),within_med=np.median(g('within')),amp_dev_med=np.median(g('amp_dev')),amp_span_med=np.median(g('amp_span')),rssi_med=np.median(g('rssi')),noise_med=np.median(g('noise')),first_minus_last=np.median(g('start')-g('end')))
            for field in ['rssi','noise','rxT','txT','amp_span','amp_min','amp_dev','sec','crc','used','within','clip','jumps']:
                s['fixed_r_'+field]=corr(g('fixed'),g(field))
                s['dev_r_'+field]=corr(g('time_dev'),g(field))
            for prev in chs:
                if prev!=c:s['prev'+str(prev)]=np.median(g('fixed')[g('prev')==prev])
                else:s['prev'+str(prev)]=''
            result.append(s)
            print(port,c,'drift/95,step,within,fixed/95,RSSI,span,r_span,r_rssi,r_amp_dev', np.round([s[key] for key in 'temporal_med temporal95 step_med within_med fixed_med fixed95 rssi_med amp_span_med fixed_r_amp_span fixed_r_rssi dev_r_amp_dev'.split()],2))
    save('segments.csv',rows);save('metrics.csv',result)
    np.savez_compressed(p/'profiles.npz',k=k,template=t,phase=phase,amp=amp)
if __name__=='__main__':run()
