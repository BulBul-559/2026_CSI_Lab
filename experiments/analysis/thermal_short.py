"""Lag-matched packet samples without 1 s smoothing, plus a fixed-temperature control."""
from experiments.analysis.thermal_metrics import *


def profiles(a):
    raw=a['qi']
    h=(raw[:,:,1]+1j*raw[:,:,0])[:,K+26]
    assert not a['bad'].any() and (abs(h)>0).all()
    phase=np.unwrap(np.angle(h),axis=1)
    slope=phase@K/(K@K)
    z=h*np.exp(-np.log(abs(h)).mean(1)[:,None]-1j*(phase.mean(1)[:,None]+slope[:,None]*K))
    return h,z


def short(folder):
    out=folder/'results'
    m=json.loads((out/'metrics.json').read_text())
    rows=[]
    d=np.genfromtxt(out/'seconds.csv',names=True,delimiter=',',encoding='utf-8-sig')
    for name in ['rx1','rx2']:
        a=load_frame(folder/(name+'.bin'),False)
        a=a[(a['tx'].astype(np.int64)-m['tx0_us'])%2**32 < 600000000]
        us=(a['rx']-a['rx'][0]).astype(np.int64)
        # One anchor per 20 ms slot. Use actual RX times, never fill missing values.
        grid=np.arange(0,598000000,20000)
        ii=np.unique(np.searchsorted(us,grid))
        for lag in [500,1000,2000,5000,10000,20000,50000,100000,200000,500000,1000000]:
            target=us[ii]+lag
            j=np.searchsorted(us,target)
            j-=abs(us[j-1]-target)<abs(us[j]-target)
            tol=min(500,lag//10)
            ok=abs(us[j]-target)<=tol
            x,y=ii[ok],j[ok]
            h,z=profiles(a[x])
            g,w=profiles(a[y])
            ref=np.load(out/f'{name}_profiles.npz')['cfr'].mean(0)
            raw_corr=np.vdot(h,g)/np.sqrt(np.sum(abs(h)**2)*np.sum(abs(g)**2))
            rows.append(dict(rx=name,lag_ms=lag/1000,tolerance_us=tol,median_us=np.median(us[y]-us[x]),
                       pairs=len(x),raw_abs=abs(raw_corr),profile=np.vdot(z,w).real/np.sqrt(np.sum(abs(z)**2)*np.sum(abs(w)**2)),
                       centered=np.vdot(z-ref,w-ref).real/np.sqrt(np.sum(abs(z-ref)**2)*np.sum(abs(w-ref)**2)),
                       phase_deg=np.sqrt(np.mean(np.angle(w*z.conj(),deg=True)**2))))
    table(out/'packet_acf.csv',rows)
    assert all(np.ptp(d[key][240:420])<1e-8 for key in ['tx_C','rx1_C','rx2_C'])
    for k in ('rx1_rate','rx2_rate','rx1_phase_change','rx2_phase_change'):
        print(k,[round(d[k][s:s+30].mean().item(),4) for s in (240,390)])
    print('matched within window',len(np.intersect1d(*[load_frame(folder/f'rx{i}.bin',False)['seq'][1:] for i in (1,2)])))


if __name__=='__main__':
    import sys
    short(Path(sys.argv[1]))
