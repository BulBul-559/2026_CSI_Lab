"""Static run: read CRC-validated frames, align telemetry, estimate CFO and temporal correlations."""
import argparse, csv, json
from pathlib import Path
import numpy as np
from experiments.analysis.phase_drift import unit, acquire_frequency, track

WIRE=np.dtype([('magic','S4'),('seq','<u4'),('tx','<u4'),('rx','<u4'),('drop','<u4'),('rssi','i1'),('bad','u1'),('qi','i1',(53,2)),('crc','<u4')])
K=np.r_[-26:0,1:27]
assert WIRE.itemsize==132


def table(file, rows):
    with file.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def load_frame(path,probe):
    if probe:
        data=np.fromfile(path,dtype=WIRE)
    else:
        data=np.memmap(path,dtype=WIRE,mode='r')
    assert np.all(data['magic']==b'DCS1')
    return data


def temperatures(path,base,n):
    lines=path.read_text(errors='replace').splitlines()
    got=[]
    for line in lines:
        try:
            d=json.loads(line) if path.suffix=='.jsonl' else dict(item.split('=') for item in line.split()[1:])
            us,mc=int(d['us']),int(d['mc'])
            if -10000<=mc<=80000 and us:
                got.append(((us-base)%2**32/1e6,mc/1000))
        except (KeyError,ValueError):
            continue
    t,x=np.array(got).T
    sel=(t>=0)&(t<n)
    t,x=t[sel],x[sel]
    bins=t.astype(int)
    counts=np.bincount(bins,minlength=n)
    vals=np.bincount(bins,x,minlength=n)/np.where(counts,counts,np.nan)
    levels,number=np.unique(x,return_counts=True)
    return vals,dict(samples=len(x),missing_seconds=int(sum(counts==0)),levels=dict(zip(map(str,levels),map(int,number))),
                     early=x[t<30].mean(),late=x[t>=n-30].mean(),avg=x.mean(),sd=x.std())


def features(data,base,n):
    idx=(data['tx'].astype(np.int64)-base)%2**32
    sel=idx<n*1e6
    a=data[sel]
    us=idx[sel]
    assert np.all(np.diff(us)>0)
    rx=(a['rx']-a['rx'][0]).astype(np.int64)
    assert np.all(np.diff(rx)>0)
    sig=unit(a['qi'][:,31,1]+1j*a['qi'][:,31,0])
    coarse=acquire_frequency(rx,sig)
    pred,rate=track(rx*1e-6,sig,coarse)
    err=np.angle(sig*np.exp(-2j*np.pi*pred),deg=True)
    edges=np.searchsorted(us,np.arange(n+1)*1000000)
    assert min(np.diff(edges))>0
    rows=[]
    hsecs=[]
    for j,(L,U) in enumerate(zip(edges[:-1],edges[1:])):
        iq=a['qi'][L:U]
        h=(iq[:,:,1]+1j*iq[:,:,0])[:,K+26]
        mask=(abs(h)>0).all(axis=1)&(a['bad'][L:U]==0)
        h=h[mask]
        db=20*np.log10(abs(h))
        rel=db-db.mean(axis=1)[:,None]
        theta=np.unwrap(np.angle(h),axis=1)
        slope=theta@K/(K@K)
        ph=theta-theta.mean(axis=1)[:,None]-slope[:,None]*K
        # Remove packet gain, phase intercept and slope; preserve all nonlinear frequency structure.
        z=np.exp(rel*(np.log(10)/20)+1j*ph)
        hsecs.append(z.mean(0))
        rows.append(dict(count=int(U-L),used=int(sum(mask)),rssi=float(np.mean(a['rssi'][L:U])),
                         level=db.mean(),slope=np.rad2deg(slope.mean()),rate=np.median(rate[L:U]),
                         rms=np.sqrt(np.mean(err[L:U]**2)),phi1=np.rad2deg(ph[:,26].mean()),
                         amp_minus1=rel[:,25].mean(),gap_ms=np.max(np.diff(rx[max(0,L-1):U]))/1000))
    z=np.array(hsecs)
    ref=z[:30].mean(axis=0)
    for j,row in enumerate(rows):
        row.update(phase_change=np.sqrt(np.mean(np.angle(z[j]*ref.conj(),deg=True)**2)),
                   amp_change=np.sqrt(np.mean((20*np.log10(abs(z[j]/ref)))**2)))
    last=rx>=5_000_000
    q=dict(full_frames=len(data),used_frames=len(a),seconds_covered=(us[-1]-us[0])*1e-6,
           min_per_sec=int(np.diff(edges).min()),maxgap_ms=float(np.diff(rx).max()/1000),
           missed_in_output=int(a['drop'][-1])-int(a['drop'][0]),excluded_frames=int(len(a)-sum(r['used'] for r in rows)),
           rate_coarse=coarse,rate_rms_deg=np.sqrt(np.mean(err[last]**2)),
           abs_err_p95=np.percentile(abs(err[last]),95),abs_err_gt45=int((abs(err[last])>45).sum()))
    return rows,z,q


def correlate(a,b):
    mask=np.isfinite(a)&np.isfinite(b)
    if mask.sum()<3 or np.ptp(a[mask])<1e-8 or np.ptp(b[mask])<1e-8:
        return None
    return float(np.corrcoef(a[mask],b[mask])[0,1])


def detrend(x):
    t=np.arange(len(x))
    m=np.isfinite(x)
    return x-np.polyval(np.polyfit(t[m],x[m],1),t)


def thermal_corr(x,y):
    # Exclude first five seconds to avoid receiver PLL acquisition.
    x,y=x[5:],y[5:]
    def blocks(u):
        return np.nanmean(u[:len(u)//10*10].reshape(-1,10),axis=1)
    return dict(r=correlate(x,y),linear_removed=correlate(detrend(x),detrend(y)),
                change_10s=correlate(np.diff(blocks(x)),np.diff(blocks(y))),
                late=correlate(x[115:],y[115:]))


def vector_corr(z,k):
    x,y=z[:len(z)-k],z[k:]
    return np.vdot(x.ravel(),y.ravel()).real/np.sqrt(np.sum(abs(x)**2)*np.sum(abs(y)**2))


def acf(z,k):
    x,y=z[:len(z)-k],z[k:]
    return dict(lag_s=k,pairs=len(x),profile=vector_corr(z,k),
                centered=vector_corr(z-z.mean(axis=0),k),
                diff_phase_deg=np.sqrt(np.mean(np.angle(y*x.conj(),deg=True)**2)),
                diff_amp_db=np.sqrt(np.mean((20*np.log10(abs(y/x)))**2)))


def main(folder,probe=False):
    dest=folder/('preview' if probe else 'results')
    dest.mkdir(exist_ok=True)
    meta=json.loads((folder/'session.json').read_text())
    first=json.loads((folder/'tx.jsonl').open().readline())
    base=first['us']
    raw=[load_frame(folder/f'rx{i}.bin',probe) for i in [1,2]]
    n=int(min([(int(a['tx'][-1])-base)%2**32//1000000 for a in raw]))-1 if probe else meta['duration']
    if not probe:
        assert all(len(a)==r['records'] for a,r in zip(raw,meta['receivers']))
        assert not meta['after']['active']
    temps={}
    result={'seconds':n,'tx0_us':base,'sensors':{},'receivers':{}}
    for name,fn in zip(('tx','rx1','rx2'),('tx.jsonl','rx1.txt','rx2.txt')):
        temps[name],result['sensors'][name]=temperatures(folder/fn,base,n)
    per_sec=[dict(second=j,tx_C=temps['tx'][j],rx1_C=temps['rx1'][j],rx2_C=temps['rx2'][j]) for j in range(n)]
    correlations=[]
    series={}
    for i,a in enumerate(raw,1):
        name=f'rx{i}'
        rows,z,quality=features(a,base,n)
        np.savez(dest/f'{name}_profiles.npz',cfr=z,k=K)
        for j,r in enumerate(rows):
            per_sec[j].update({name+'_'+key:v for key,v in r.items()})
        tone_series={key:np.array([r[key] for r in rows]) for key in rows[0]}
        series[name]=tone_series
        quality['start_end']={k:[float(np.mean(v[:30])),float(np.mean(v[-30:]))] for k,v in tone_series.items()}
        block_a,block_b=z[:30].mean(0),z[-30:].mean(0)
        quality['end_diff_deg']=np.sqrt(np.mean(np.angle(block_b*block_a.conj(),deg=True)**2))
        quality['end_diff_db']=np.sqrt(np.mean((20*np.log10(abs(block_b/block_a)))**2))
        result['receivers'][name]=quality
        for key in ('rate','phi1','amp_minus1','rssi','slope','phase_change','amp_change'):
            for temp in ('tx',name):
                correlations.append(dict(signal=name+'_'+key,temperature=temp,**thermal_corr(temps[temp],tone_series[key])))
        lags=[acf(z,lag) for lag in range(n//2+1)]
        table(dest/f'{name}_acf.csv',lags)
        quality['lags']=[v for v in lags if v['lag_s'] in (1,10,30,60,90,120,180,240,300)]
        quality['low_profile']=min(v['profile'] for v in lags)
        quality['first_half']=next((v['lag_s'] for v in lags if v['centered']<.5),None)
    for key in ['rate','phi1','amp_minus1']:
        correlations.append(dict(signal='rx1_minus_rx2_'+key,temperature='rx1_minus_rx2',
           **thermal_corr(temps['rx1']-temps['rx2'],series['rx1'][key]-series['rx2'][key])))
    result['paired']=len(np.intersect1d(raw[0]['seq'],raw[1]['seq'],assume_unique=True))
    table(dest/'seconds.csv',per_sec)
    table(dest/'temperature_corr.csv',correlations)
    (dest/'metrics.json').write_text(json.dumps(result,indent=2))
    print('Wrote',dest,n,'seconds',result['paired'],'paired',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('folder',type=Path)
    p.add_argument('--preview',action='store_true')
    args=p.parse_args()
    main(args.folder,args.preview)
