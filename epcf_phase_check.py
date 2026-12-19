"""HE20 paired captures. Run with the path to paired.npz; no radio control."""
import sys
from pathlib import Path
import numpy as np

def unit(x):
    return x/np.linalg.norm(x,axis=1,keepdims=True)

def rotate(h,r):
    return h*np.exp(-1j*np.angle(h@r.conj()))[:,None]

def check(h,train):
    x=unit(h)
    ref=unit(rotate(x[train],x[0]).mean(0,keepdims=True))[0]
    y=x[~train]
    raw=np.linalg.norm(y-ref,axis=1)**2
    aligned=rotate(y,ref)
    err=np.linalg.norm(aligned-ref,axis=1)**2
    sim=abs(y@ref.conj())
    # Scheme 3: reference from each packet's own sum
    s=rotate(y,np.ones(len(ref)))
    sref=rotate(ref[None,:],np.ones(len(ref)))[0]
    # Scheme 4: fit the relative slope after removing a common phase
    k=np.r_[-122:-1,2:123]
    ph=np.unwrap(np.angle(aligned*ref.conj()),axis=1)
    b=ph@k/(k@k)
    corrected=rotate(aligned*np.exp(-1j*b[:,None]*k),ref)
    dist=np.linalg.norm(corrected-ref,axis=1)**2
    print('N',len(y),'similarity p05 median',np.percentile(sim,[5,50]),
          'raw aligned slope MSE',raw.mean(),err.mean(),dist.mean(),
          'common reduction %',100*(1-err.mean()/raw.mean()),
          'scheme3 MSE',np.mean(np.linalg.norm(s-sref,axis=1)**2),
          'rho p05',np.percentile(abs(y.sum(1))/abs(y).sum(1),5),
          'abs edge-edge angle p50 p95',np.percentile(abs(np.degrees(b*244)),[50,95]))
    return y,ref

if __name__=='__main__':
    d=np.load(Path(sys.argv[1]))
    q=d['qi']
    assert q.shape[2:]==(245,2)
    z=(q[...,1]+1j*q[...,0])[:,:,np.abs(np.arange(-122,123))>1]
    t=(d['tx_us'].astype(np.int64)-int(d['tx_us'][0]))%2**32
    print(len(t),t[-1],(t<1e6).sum())
    (a,r),(b,s)=[check(h,t<1e6) for h in z]
    print('balanced two receivers single rotation similarity median',np.median(abs(a@r.conj()+b@s.conj())/2))
