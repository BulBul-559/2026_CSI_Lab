"""Repeat metrics on the intersection, and test correlation after warm-up."""
from experiments.analysis.thermal_metrics import *


def check(folder):
    dest=folder/'results'
    m=json.loads((dest/'metrics.json').read_text())
    n,base=m['seconds'],m['tx0_us']
    d=np.genfromtxt(dest/'seconds.csv',names=True,delimiter=',',encoding='utf-8-sig')
    data=[load_frame(folder/f'rx{i}.bin',False) for i in (1,2)]
    ids,ix,iy=np.intersect1d(data[0]['seq'],data[1]['seq'],return_indices=True,assume_unique=True)
    assert np.array_equal(data[0]['tx'][ix],data[1]['tx'][iy])
    assert len(ids)==m['paired']
    for raw in data:
        assert np.all(np.diff(raw['seq'].astype(np.int64))>0)
    changes=[]
    for i,keep in enumerate([ix,iy],1):
        name=f'rx{i}'
        raw=data[i-1][keep]
        p,z,q=features(raw,base,n)
        z0=np.load(dest/f'{name}_profiles.npz')['cfr']
        t=d['tx_C'][5:]
        hz=np.array([r['rate'] for r in p])
        phi=np.array([r['phi1'] for r in p])
        assert all(r['used']>0 for r in p)
        print(name,'paired min/window',min(r['used'] for r in p),'RMS phase error',q['rate_rms_deg'])
        for lag in (1,10,30,60,90,120,180,240,300):
            a=acf(z0,lag)
            b=acf(z,lag)
            changes.append(dict(rx=name,lag_s=lag,all_acf=a['centered'],paired_acf=b['centered'],
                    all_phase=a['diff_phase_deg'],paired_phase=b['diff_phase_deg'],
                    paired_rate_tx_r=correlate(t,hz[5:]),paired_phi_tx_r=correlate(t,phi[5:])))
        # sensitivity to removing warm-up, residual slope across all 600 seconds and center bins
        for a in (z0,z0[120:],z0[:,abs(K)>1]):
            print(name,a.shape,'acf',[(k,round(acf(a,k)['centered'],4)) for k in [1,10,30,60,120,180,240]])
        j=np.where(np.diff(data[i-1]['drop'].astype(int))>0)[0]
        print(name, 'drops',len(j),'first last', [(int(data[i-1]['tx'][l])-base)*1e-6 for l in list(j[:1])+list(j[-1:])])
    table(dest/'paired_check.csv',changes)
    # Dependence of the temperature association on time scale, avoiding inference from serially correlated bins.
    rows=[]
    for k in ['rx1_rate','rx2_rate','rx1_phi1','rx2_phi1','rx1_phase_change','rx2_phase_change']:
        for start,end in [(5,600),(5,120),(120,600),(300,600)]:
            x=d['tx_C'][start:end]
            y=d[k][start:end]
            rows.append(dict(key=k,start=start,end=end,sd_C=np.nanstd(x),pearson=correlate(x,y),
                             trend_removed=correlate(detrend(x),detrend(y)),
                             changes_10s=thermal_corr(d['tx_C'][start-5:end],d[k][start-5:end])['change_10s']))
    table(dest/'segments.csv',rows)
    print('max diff',max(abs(v['all_acf']-v['paired_acf']) for v in changes))

if __name__=='__main__':
    import sys
    check(Path(sys.argv[1]))
