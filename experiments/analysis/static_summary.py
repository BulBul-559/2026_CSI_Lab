"""Build CSV and consistency checks for the two exploratory and three static measurements."""
import csv
import datetime
import json
from pathlib import Path
import numpy as np

from csi_lab.resources import ROOT as BASE
ROOT = BASE/'runs/static-1215'
PATHS = [BASE/f'runs/drift-1215{c}' for c in 'ab'] + [ROOT/f'run{i}' for i in range(1,4)]


def read(folder, label, start):
    c = json.loads((folder/'capture.json').read_text())
    p = json.loads((folder/'phase.json').read_text())
    a, b = c['receivers']
    assert not (a['error'] or b['error'])
    assert c['seconds']==30 and p['test_from_s']==5 and p['tau_ms']==12
    assert [c['before'][k] for k in ('channel','period_us','payload','rate_mbps')]==[11,500,48,24]
    assert c['sent']==c['after']['done']-c['before']['done']
    with np.load(folder/'paired.npz') as raw, np.load(folder/'phases.npz') as v:
        n = c['paired']
        assert len(np.unique(raw['seq']))==len(raw['seq'])==n
        assert np.array_equal(raw['seq'],v['seq'])
        assert raw['qi1'].shape==raw['qi2'].shape==(n,53,2)
        assert np.all(np.isfinite(v['balanced_deg']))
        t=v['time_s']
        assert np.all(np.diff(t)>0) and 29.9<t[-1]<30.1
        sel=t>=5
        res=v['balanced_deg'][sel]
        pred=v['degrees'][3,sel]
        assert np.isclose(np.sqrt(np.mean(pred**2)),p['predicted']['rms_deg'])
        assert np.isclose(np.sqrt(np.mean(res**2)),p['balanced_tone']['rms_deg'])
        full=list(p['balanced_crosscheck'].values())
        assert len(full)==52
        assert all(d['n']==len(res) for d in full)
        rm=np.array([d['rms_deg'] for d in full])
        assert np.allclose(np.percentile(rm,[0,50,100]),p['symmetric_min_median_max'])
        chunks=[np.sqrt(np.mean(v['balanced_deg'][(t>=j)&(t<j+1)]**2)) for j in range(5,30)]
        return dict(run=label,start=start,tx=c['sent'],rx1=a['received'],rx2=b['received'],paired=n,
                    paired_pct=100*n/c['sent'],hz=n/30,scored=len(res),
                    rssi1=a['median_rssi'],rssi2=b['median_rssi'],crc1=a['crc'],crc2=b['crc'],
                    drops1=a['drops'],drops2=b['drops'],max_gap_ms=np.max(np.diff(t))*1000,
                    init_hz=p['coarse_hz'],early_hz=p['rate_first_hz'],late_hz=p['rate_last_hz'],
                    raw=p['raw']['rms_deg'],fixed=p['fixed']['rms_deg'],pll=p['predicted']['rms_deg'],
                    pll_max=abs(pred).max(),pll_gt45=int((abs(pred)>45).sum()),
                    common=p['common_rms_min_median_max'][1],slope=p['slope_rms_min_median_max'][1],
                    min52=rm.min(),median52=np.median(rm),max52=rm.max(),
                    rms5=np.sqrt(np.mean(res**2)),p95_5=np.percentile(abs(res),95),
                    max5=abs(res).max(),gt45_5=int((abs(res)>45).sum()),
                    worst_second_5=max(chunks),all_tones_gt45=sum(d['above_45'] for d in full))


def summary():
    stamps=json.loads((ROOT/'times.json').read_text())
    starts=[datetime.datetime.fromisoformat(s['start']) for s in stamps]
    assert len(starts)==3
    pauses=[(b-a).total_seconds()-30 for a,b in zip(starts,starts[1:])]
    rows=[read(f,l,d) for f,l,d in zip(PATHS,['A','B','R1','R2','R3'],['','']+[s.strftime('%H:%M:%S') for s in starts])]
    return rows,pauses


if __name__=='__main__':
    rows,pauses=summary()
    print('Gaps', pauses)
    with (ROOT/'summary.csv').open('w',encoding='utf-8-sig',newline='') as out:
        w=csv.DictWriter(out,fieldnames=rows[0])
        w.writeheader()
        w.writerows(rows)
    for row in rows:
        print({k:round(v,4) if isinstance(v,float) else v for k,v in row.items()})
