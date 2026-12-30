"""Analyze simultaneous dual CSI using only wrapped phase and causal one-step predictions."""
import argparse
import json
from pathlib import Path

import numpy as np

TAU = .012
START = 5.
TAU_RAD = 2*np.pi


def unit(z):
    return z / np.maximum(abs(z), 1e-12)


def acquire_frequency(us, u):
    # Periodogram on the actual RX1 microsecond grid. Holes have zero weight.
    # Accumulate power noncoherently over eight 125 ms blocks.
    nfft = 250000
    bins = np.arange(-12500, 12501)
    power = np.zeros(len(bins))
    for j in range(8):
        which = (us//125000 == j)
        tmp = np.zeros(nfft, complex)
        np.add.at(tmp, us[which] % 125000, u[which])
        power += abs(np.fft.fft(tmp)[bins])**2
    return int(bins[power.argmax()]*4)


def track(t, u, coarse, tau=TAU):
    """Predict the current phase (cycles), then feed its error back for later packets."""
    phase, freq, last = 0., float(coarse), 0.
    prediction = np.zeros(len(t))
    rate = np.zeros(len(t))
    for i, (now, sample) in enumerate(zip(t, u)):
        dt = now-last
        last = now
        phase += freq*dt
        prediction[i], rate[i] = phase, freq
        error = np.angle(sample*np.exp(-1j*TAU_RAD*phase))/TAU_RAD
        step = min(dt, .003)
        r = np.exp(-step/tau)
        phase += (1-r*r)*error
        freq += (1-r)**2/max(step, .0003)*error
    return prediction, rate


def stats(u):
    deg = np.angle(u, deg=True)
    return dict(n=len(u), coherence=float(abs(np.mean(u))), rms_deg=float(np.sqrt(np.mean(deg**2))),
                median_abs_deg=float(np.median(abs(deg))), p95_abs_deg=float(np.percentile(abs(deg),95)),
                p99_abs_deg=float(np.percentile(abs(deg),99)), above_45=int((abs(deg)>45).sum()))


def analyze(folder, tone=5):
    data = np.load(folder/'paired.npz')
    rx = data['rx_us1']
    us = (rx-rx[0]).astype(np.int64)
    if np.any(np.diff(us)<=0) or us[-1] < 6000000:
        raise ValueError('Need at least six seconds of increasing RX timestamps')
    k = 26+tone
    def values(i):
        raw = data[f'qi{i}']
        h = raw[:,:,1] + 1j*raw[:,:,0]
        h[data[f'invalid{i}'], :2] = 0
        return h
    a, b = values(1), values(2)
    valid = (abs(a[:,k])>0) & (abs(b[:,k])>0)
    a, b, us = a[valid], b[valid], us[valid]
    t = us*1e-6
    x, y = unit(a[:,k]), unit(b[:,k])
    d = x*y.conj()
    coarse = acquire_frequency(us, d)
    pred, rate = track(t, d, coarse)
    residual = d*np.exp(-1j*TAU_RAD*pred)
    test = t>=START
    fixed = d*np.exp(-1j*TAU_RAD*t*coarse)
    fixed *= np.exp(-1j*np.angle(fixed[~test].mean()))
    # One common rotation applied to every tone. Calibrate constant tone offsets only on warm-up.
    all_diff = a*b.conj()
    all_corr = unit(all_diff)*np.exp(-1j*TAU_RAD*pred[:,None])
    cal = (t>=1)&(t<START)
    all_corr *= np.exp(-1j*np.angle(all_corr[cal].sum(axis=0)))
    by_tone = {str(j-26): stats(all_corr[test & (abs(all_diff[:,j])>0), j])
               for j in range(53) if j != 26 and np.any(test & (abs(all_diff[:,j])>0))}
    rms = [v['rms_deg'] for v in by_tone.values()]
    # Optional same-packet slope correction. Fit only on the opposite parity,
    # omitting the anchor. Never use the evaluated tone to estimate its slope.
    tones = np.arange(-26,27)
    after, symmetric = {}, {}
    best = None
    for parity in (0,1):
        src = (tones%2 == parity) & (tones!=0) & (tones!=tone)
        dst = (tones%2 != parity) & (tones!=0)
        col = tones[src] - np.mean(tones[src])
        slope = (np.unwrap(np.angle(all_corr[:,src]),axis=1) @ col) / (col @ col)
        adjusted = all_corr[:,dst]*np.exp(-1j*slope[:,None]*(tones[dst]-tone))
        good = test & np.all(abs(all_diff[:,src])>0, axis=1)
        for j, k2 in enumerate(tones[dst]):
            after[str(k2)] = stats(adjusted[good & (abs(adjusted[:,j])>0),j])
        # Balanced positive/negative frequency bins suppress timing slope in the tracker.
        # Each test tone belongs to the opposite parity from ALL tracking inputs.
        train = (tones%2 == parity) & (tones!=0)
        normalized = unit(all_diff)
        pilot = unit(normalized[:,train].mean(axis=1))
        phase, _ = track(t, pilot, acquire_frequency(us, pilot))
        rot = normalized*np.exp(-1j*TAU_RAD*phase[:,None])
        rot *= np.exp(-1j*np.angle(rot[cal].sum(axis=0)))
        grid = tones[train]
        slope = (np.unwrap(np.angle(rot[:,train]),axis=1) @ grid)/(grid @ grid)
        corrected = rot[:,dst]*np.exp(-1j*slope[:,None]*tones[dst])
        good = test & np.all(abs(all_diff[:,train])>0,axis=1)
        for j, k2 in enumerate(tones[dst]):
            symmetric[str(k2)] = stats(corrected[good & (abs(corrected[:,j])>0),j])
            if k2 == tone:
                best = corrected[:,j]
    result = dict(tone=tone, test_from_s=START, tau_ms=TAU*1000, duration=float(t[-1]),
                  coarse_hz=coarse, rate_first_hz=float(np.median(rate[(t>=1)&(t<2)])),
                  rate_last_hz=float(np.median(rate[t>t[-1]-1])),
                  raw=stats(d[test]), fixed=stats(fixed[test]), predicted=stats(residual[test]),
                  common_rms_min_median_max=np.percentile(rms,[0,50,100]).tolist(),
                  slope_rms_min_median_max=np.percentile([m['rms_deg'] for m in after.values()],[0,50,100]).tolist(),
                  symmetric_min_median_max=np.percentile([m['rms_deg'] for m in symmetric.values()],[0,50,100]).tolist(),
                  balanced_tone=symmetric[str(tone)], balanced_crosscheck=symmetric,
                  tones_after_static_calibration=by_tone, slope_crosscheck=after)
    (folder/'phase.json').write_text(json.dumps(result,indent=2))
    print(json.dumps({k:v for k,v in result.items() if k not in ('tones_after_static_calibration','slope_crosscheck','balanced_crosscheck')},indent=2))
    phases = np.angle([x,y,d,residual], deg=True)
    np.savez(folder/'phases.npz', time_s=t, seq=data['seq'][valid], degrees=phases,
             rate_hz=rate, predicted_cycles=pred, balanced_deg=np.angle(best,deg=True))
    return t, phases, rate, result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('folder', type=Path)
    parser.add_argument('--plot', action='store_true')
    args = parser.parse_args()
    t, phases, rate, report = analyze(args.folder)
    if args.plot:
        from experiments.analysis.phase_plot import draw
        draw(args.folder, t, phases, rate, report)
