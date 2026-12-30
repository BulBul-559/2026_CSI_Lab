from experiments.analysis.watch_plots import *
from experiments.analysis.watch_analyze import blocks
# Wrapped phase increments across 8 bins, no global phase unwrapping.
l=np.flatnonzero((k[8:]-k[:-8])==8)
D=[];alt=[]
for m in blocks[:int(rows[-1]['j'])+1]:
    if not m['paired']:continue
    with np.load(p/('%03d.npz'%m['j'])) as raw:
        q=raw['qi'][:,:,(k+122).astype(int)]
    h=q[...,1]+1j*q[...,0]
    b=h[:,:,l+8]*h[:,:,l].conj()
    b=np.divide(b,abs(b),out=np.full_like(b,np.nan+1j*np.nan),where=abs(b)>0)
    b*=np.exp(-1j*np.angle(np.nanmean(b,axis=2,keepdims=True)))
    alt.extend(np.nanmedian(b.real,axis=1)+1j*np.nanmedian(b.imag,axis=1))
    h=h[:,(h!=0).all(axis=(0,2))]
    if not h.shape[1]:continue
    u=h[:,:,l+8]*h[:,:,l].conj()
    u/=abs(u)
    u*=np.exp(-1j*np.angle(u.mean(2,keepdims=True)))
    D.extend(np.median(u.real,axis=1)+1j*np.median(u.imag,axis=1))
D=np.array(D);alt=np.array(alt)
assert len(D)==len(rows)
out=[]
for port in ports:
    for c in chs:
        ids=idx(port,c)
        y=D[ids]
        ref=np.median(y.real,axis=0)+1j*np.median(y.imag,axis=0)
        err=rms(np.rad2deg(np.angle(y*ref.conj())))
        v=alt[ids]
        ref2=np.nanmedian(v.real,axis=0)+1j*np.nanmedian(v.imag,axis=0)
        check=np.nanmean(np.rad2deg(np.angle(v*ref2.conj()))**2,axis=1)**.5
        print('partial bins corr',round(corr(err,check),4),'max',np.round(check.max(),2))
        print(port,c,'percentiles',np.round(np.percentile(err,[50,95,100]),3),'correlation',round(corr(err,g(ids,'time_dev')),3),'peak s',np.round(g(ids,'sec')[np.argsort(-err)[:3]]))
        for j,e,v2 in zip(ids,err,check):
            out.append(dict(port=port,ch=c,sec=rows[j]['sec'],local_deg=e,partial_deg=v2))
save('local.csv',out)
