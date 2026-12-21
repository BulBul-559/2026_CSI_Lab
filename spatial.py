"""Inter-receiver CSI before per-board reference rotation or slope correction."""
import numpy as np
from viewer import cfr
from radio import key


def differential(rx, limit=200):
    a,b=(list(r.rows.copy()) for r in rx)
    right={key(f):f for f in b}
    left=[f for f in a if key(f) in right][-limit:]
    if not left:
        return None
    z=cfr(left)*np.conj(cfr([right[key(f)] for f in left]))
    z[abs(z)==0]=np.nan
    # Instantaneous common rotation tracker, weighted by the product of magnitudes.
    total=np.nansum(z,axis=1)
    support=np.nansum(abs(z),axis=1)
    quality=abs(total)/np.maximum(support,1)
    phase=np.angle(total)
    phase[(quality<.1)|(support==0)]=np.nan
    corrected=z*np.exp(-1j*phase[:,None])
    def packed(values):
        # 0..254 maps to -180..180 degrees, 255 marks nulls.
        return np.nan_to_num(np.round(127+127*np.angle(values)/np.pi),nan=255).astype('uint8').tolist()
    return dict(raw=packed(z),clean=packed(corrected),
                phase=[round(float(t),2) if np.isfinite(t) else None for t in np.degrees(phase)],
                age=[((left[-1].tx_us-f.tx_us)&0xffffffff)/1000 for f in left],
                seq=[f.seq for f in left],quality=round(float(quality[-1]),3))
