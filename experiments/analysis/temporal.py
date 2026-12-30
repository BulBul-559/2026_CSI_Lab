"""Same-receiver time variation, three static 30 s runs. No per-run shape recalibration."""
import json, csv
from pathlib import Path
from itertools import combinations
import numpy as np
from experiments.analysis.phase_drift import track, unit, acquire_frequency

from csi_lab.resources import ROOT as LAB_ROOT
ROOT = LAB_ROOT/'runs/static-1215'
OUT = ROOT/'temporal'
K = np.r_[-26:0,1:27]

def rms(x):
    return float(np.sqrt(np.mean(x*x)))

def measure(run,i):
    with np.load(ROOT/f'run{run}/paired.npz') as d:
        iq=d[f'qi{i}']
        h=(iq[:,:,1]+1j*iq[:,:,0])[:,K+26]
        assert np.all(abs(h)>0) and not np.any(d[f'invalid{i}'])
        us=(d[f'rx_us{i}']-d[f'rx_us{i}'][0]).astype(np.int64)
        rssi=d[f'rssi{i}'].astype(float)
        tx=d['tx_us'].astype(np.int64)
    assert np.all(np.diff(us)>0) and 29.95e6<us[-1]<30.01e6
    am=20*np.log10(abs(h))
    level=am.mean(axis=1)
    amp=am-level[:,None]
    theta=np.rad2deg(np.unwrap(np.angle(h),axis=1))
    slope=(theta@K)/(K@K)
    ph=theta-theta.mean(axis=1)[:,None]-slope[:,None]*K
    assert np.max(abs(ph))<90
    t=us*1e-6
    tone=unit(h[:,K==5].ravel())
    pred,f=track(t,tone,acquire_frequency(us,tone))
    err=np.angle(tone*np.exp(-2j*np.pi*pred),deg=True)
    cuts=np.searchsorted(us,np.arange(31)*1000000)
    cuts[-1]=len(us)
    sec=np.column_stack([rssi,level,slope,f,amp,ph])
    sec=np.add.reduceat(sec,cuts[:-1],axis=0)/np.diff(cuts)[:,None]
    # The initialization transient of the tracker is excluded in frequency statistics.
    sec[0,3]=np.nan
    stats=dict(rx=i,run=run,n=len(t),rssi_avg=rssi.mean(),rssi_median=np.median(rssi),rssi_sd=rssi.std(),
               level=level.mean(),level_sd=level.std(),slope_avg=slope.mean(),slope_sd=slope.std(),
               first_f=np.median(f[(t>=1)&(t<2)]),last_f=np.median(f[t>=29]),pll_rms=rms(err[t>=5]),
               raw_phase_step_abs_median=np.median(abs(np.angle(tone[1:]*tone[:-1].conj(),deg=True))),
               amp_scatter=rms(amp-amp.mean(0)),phase_scatter=rms(ph-ph.mean(0)),
               amp_sec_scatter=rms(sec[:,4:56]-sec[:,4:56].mean(0)),
               phase_sec_scatter=rms(sec[:,56:]-sec[:,56:].mean(0)))
    return stats,sec,tx,amp,ph

def dump(name,rows):
    with (OUT/name).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

def main():
    OUT.mkdir(exist_ok=True)
    records,compare,lag_rows,short,sec_rows,tone_rows=[],[],[],[],[],[]
    for i in (1,2):
        blocks=[measure(run,i) for run in (1,2,3)]
        rec,sec,times,amp,ph=zip(*blocks)
        records.extend(rec)
        sec=np.stack(sec)
        for j,ss in enumerate(sec,1):
            for n,row in enumerate(ss):
                sec_rows.append(dict(rx=i,run=j,time_s=n+.5,rssi=row[0],csi_level=row[1],slope=row[2],hz=row[3],
                                     amp_vs_R1_db=rms(row[4:56]-sec[0,:,4:56].mean(0)),
                                     phase_vs_R1_deg=rms(row[56:]-sec[0,:,56:].mean(0))))
        np.savez(OUT/f'rx{i}.npz',seconds=sec,tones=K)
        avg=sec.mean(axis=1)
        for j,l in combinations(range(3),2):
            dif=avg[l]-avg[j]
            a,p=dif[4:56],dif[56:]
            compare.append(dict(rx=i,pair=f'R{j+1}-R{l+1}',rssi_delta=dif[0],level_delta=dif[1],
                                slope_delta=dif[2],amp_rms=rms(a),ph_rms=rms(p),
                                amp_max=abs(a).max(),amp_tone=K[abs(a).argmax()],
                                phase_max=abs(p).max(),phase_tone=K[abs(p).argmax()]))
        for idx,k in enumerate(K):
            tone_rows.append(dict(rx=i,k=k,**{f'amp_R{r+1}':avg[r,4+idx] for r in range(3)},
                                  **{f'phase_R{r+1}':avg[r,56+idx] for r in range(3)}))
        # Each 1 s window contributes its mean profile. Lag comparisons never bridge unsampled intervals by interpolation.
        for lag in (1,2,5,10,15,20,25,90,180):
            diff=sec[:,lag:]-sec[:,:-lag] if lag<30 else sec[lag//90:]-sec[:-lag//90]
            diff=diff.reshape(-1,sec.shape[-1])
            lag_rows.append(dict(rx=i,lag_s=lag,window_pairs=len(diff),rssi_db=rms(diff[:,0]),
                                 csi_level_db=rms(diff[:,1]),slope_deg_per_tone=rms(diff[:,2]),
                                 amp_db=rms(diff[:,4:56]),phase_deg=rms(diff[:,56:])))
        # Match packet pairs by actual TX time within +/-0.25 ms, without assuming a uniform cadence.
        for lag in (.001,.01,.1,1,10,20,90,180):
            diffs=[]
            offset=int(lag//90)
            for j in range(3-offset):
                l=j+offset
                t=times[l]
                target=times[j]+round(lag*1e6)
                a=np.searchsorted(t,target).clip(1,len(t)-1)
                a-=(abs(t[a-1]-target)<=abs(t[a]-target))
                use=abs(t[a]-target)<=250
                diffs.append(np.array([((q[l][a[use]]-q[j][use])**2).mean(axis=1) for q in (amp,ph)]))
            d=np.concatenate(diffs,axis=1)
            short.append(dict(rx=i,lag_s=lag,packet_pairs=d.shape[1],amp_db=np.sqrt(d[0].mean()),phase_deg=np.sqrt(d[1].mean())))
    for name,rows in [('runs',records),('contrast',compare),('window_lags',lag_rows),('packet_lags',short),
                      ('seconds',sec_rows),('tones',tone_rows)]:
        dump(name+'.csv',rows)
        if name not in ('tones','seconds'):
            print(name)
            for row in rows:
                print(*[round(float(v),5) if isinstance(v,(float,np.floating)) else v for v in row.values()])

if __name__=='__main__':
    main()
