"""Local dual CSI monitor. Transmission is leased by the open page."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit, parse_qs

import numpy as np

from radio import command, connect, key, options

ROOT = Path(__file__).resolve().parent
SPAN = 2_000_000
BIN = 10_000
ROWS = SPAN // BIN
CIR_LENGTH = {53:64,57:64,117:128,245:256}
TONE = np.arange(-26, 27, dtype=np.float32)


def cfr(frames):
    pairs = np.frombuffer(b"".join(f.tones for f in frames), np.int8).reshape(len(frames), -1, 2)
    h = pairs[:, :, 1] + np.complex64(1j)*pairs[:, :, 0]
    mid=h.shape[1]//2
    guard=1 if mid in (58,122) else 0
    h[:, mid-guard:mid+guard+1] = np.nan
    h[[bool(f.invalid) for f in frames], :2] = np.nan
    return h


def slopes(angles):
    mask = np.isfinite(angles)
    cols = np.arange(angles.shape[1])
    prev = np.maximum.accumulate(np.where(mask, cols, 0), axis=1)
    filled = np.take_along_axis(np.nan_to_num(angles), prev, axis=1)
    unwrapped = np.unwrap(filled, axis=1)
    count = mask.sum(axis=1).clip(min=1)
    x = (cols - ((mask*cols).sum(axis=1)/count)[:, None])*mask
    slope = (x*unwrapped).sum(axis=1)/(x*x).sum(axis=1).clip(min=1)
    return slope[:, None]*x


def cir_response(h):
    """Signed circular delay relative to RX timing, no peak shifting."""
    width=h.shape[1]
    n=CIR_LENGTH[width]
    spectrum=np.zeros((len(h),n),np.complex64)
    spectrum[:,np.arange(width)-width//2]=np.nan_to_num(h)
    return np.fft.fftshift(np.fft.ifft(spectrum,axis=1),axes=1)


def corrected(h, factor):
    return h if factor is None else h * factor


def power_delay_profile(frames, factor=None):
    """Average measured linear power before peak normalization, without shifting taps."""
    total=None
    count=0
    first=last=None
    for start in range(0,len(frames),256):
        batch=frames[start:start+256]
        power=np.abs(cir_response(corrected(cfr(batch),factor)))**2
        valid=np.flatnonzero(np.max(power,axis=1)>0)
        if not len(valid):
            continue
        if first is None:
            first=batch[valid[0]].tx_us
        last=batch[valid[-1]].tx_us
        summed=power.sum(axis=0,dtype=np.float64)
        total=summed if total is None else total+summed
        count+=len(valid)
    if not count:
        return dict(count=0,span=0,db=[])
    mean=total/count
    db=10*np.log10(np.maximum(mean/mean.max(),1e-12))
    return dict(count=count,span=((last-first)&0xffffffff)/1000,db=db.round(3).tolist())


def planes(frames, ref, anchor, align, detrend, iq, width=53, packet=False, cir=False, factor=None, *, height=ROWS):
    empty = np.full((height, width), np.nan, np.float32)
    if not frames:
        return empty, empty
    bins = (np.arange(len(frames)-1,-1,-1) if packet else
            np.array([((anchor-f.tx_us) & 0xffffffff)//BIN for f in frames]))
    if cir:
        # Retain the original timing slope, applying only the optional fixed rotation.
        ends=np.r_[np.flatnonzero(np.diff(bins)),len(frames)-1]
        z=cir_response(corrected(cfr([frames[j] for j in ends]),factor))
        mag=np.abs(z)
        peak=mag.max(axis=1,keepdims=True)
        db=20*np.log10(np.maximum(mag/np.where(peak>0,peak,1),1e-3))
        left,right=empty.copy(),empty.copy()
        left[bins[ends]]=np.where(peak>0,db,np.nan)
        right[bins[ends]]=np.where((peak>0)&(db>-60),np.angle(z,deg=True),np.nan)
        return left,right
    h = cfr(frames)
    db = 20*np.log10(np.maximum(np.abs(h), 1))
    db -= np.nanmedian(db, axis=1)[:, None]
    if align:
        reference = cfr([ref])[0]
        inner = np.nansum(h*reference.conj(), axis=1)
        h *= np.exp(-1j*np.angle(inner))[:, None]
        h[abs(inner) == 0] = np.nan
    if detrend:
        h *= np.exp(-1j*slopes(np.angle(h)))
    # Frames are in transmit order, with newest last. Never average
    # unaligned complex values across a random common phase.
    boundaries = np.r_[0, np.flatnonzero(np.diff(bins))+1]
    ends = np.r_[boundaries[1:], len(h)]
    rows = bins[boundaries]

    def mean(values):
        sums = np.add.reduceat(np.nan_to_num(values), boundaries, axis=0)
        counts = np.add.reduceat(np.isfinite(values).astype(np.int32), boundaries, axis=0)
        return np.divide(sums, counts, out=np.full_like(sums, np.nan), where=counts > 0)

    z = mean(h) if align else h[ends-1]
    # A fixed per-tone rotation commutes with the complex mean. Keep the
    # original slope fit and phase reference identical for on/off comparisons.
    if iq or not align:
        z = corrected(z, factor)
    left, right = empty.copy(), empty.copy()
    if iq:
        left[rows], right[rows] = z.real, z.imag
    else:
        left[rows] = mean(db)
        angle = np.angle(z)
        if align:
            # Center the frequency profile, skipping DC and invalid leading tones.
            mask = np.isfinite(angle)
            prev = np.maximum.accumulate(np.where(mask, np.arange(width), 0), axis=1)
            filled = np.take_along_axis(np.nan_to_num(angle), prev, axis=1)
            profile = np.where(mask, np.unwrap(filled, axis=1), np.nan)
            angle = profile - np.nansum(profile, axis=1, keepdims=True)/mask.sum(axis=1, keepdims=True).clip(min=1)
            if factor is not None:
                angle += np.angle(factor)
        right[rows] = np.rad2deg(angle)
    return left, right


def render(receivers, query, width=53, factor=None, *, packet_limit=None):
    align = query.get("align") != ["0"]
    detrend = query.get("slope") == ["1"]
    iq = query.get("mode") == ["iq"]
    cir = query.get("mode") == ["cir"]
    pdp = query.get("mode") == ["pdp"]
    if cir or pdp:
        width=CIR_LENGTH[width]
    paired = query.get("paired") != ["0"]
    packet = query.get("axis")==["packet"]
    fixed = query.get("limit", [""])[0]
    snapshots = [r.rows.copy() for r in receivers]
    latest = [s[-1] for s in snapshots if s]
    if not latest:
        return {}, b""
    # Reference the same TX clock on both sides, including its 32-bit wrap.
    anchor = max(latest, key=lambda f: f.seq).tx_us
    visible = [{key(f): f for f in s if ((anchor-f.tx_us) & 0xffffffff) < SPAN} for s in snapshots]
    common = set.intersection(*(set(v) for v in visible))
    meta = dict(rows=ROWS, paired=len(common), union=len(set.union(*(set(v) for v in visible))),
                seq=max(f.seq for f in latest), receivers=[])
    layers = []
    if packet:
        limit = ROWS if packet_limit is None else packet_limit
        if paired and len(snapshots)>1:
            history = [{key(f):f for f in s} for s in snapshots]
            shared = [k for k in history[0] if all(k in h for h in history[1:])][-limit:]
            packet_frames = [[lane[k] for k in shared] for lane in history]
        else:
            packet_frames = [list(s)[-limit:] for s in snapshots]
        # Size an archive after pairing. A live view keeps its fixed rolling grid.
        if packet_limit is not None:
            meta["rows"] = max(1, max(map(len, packet_frames)))
            keys = [{key(f) for f in lane} for lane in packet_frames]
            meta["packetPairs"] = len(set.intersection(*keys))
    for index,(r, window, snapshot) in enumerate(zip(receivers, visible, snapshots)):
        last = snapshot[-1] if snapshot else None
        if packet:
            frames = packet_frames[index]
        else:
            frames = [f for k, f in window.items() if not paired or k in common]
        if not pdp:
            layers.append(planes(frames, r.reference, anchor, align, detrend, iq,width,packet,cir,factor,
                                 height=meta["rows"]))
        # Use a single measured packet for all three readings, never a display-filled row.
        sample=frames[-1] if frames else None
        noise=getattr(sample,'noise_floor',None)
        if noise is not None and not -128<noise<-1:
            noise=None
        rssi=sample.rssi if sample else None
        meta["receivers"].append(dict(port=r.name, packets=len(window), total=r.count,
            rssi=rssi,noiseFloor=noise,snr=rssi-noise if noise is not None and rssi>noise else None,
            bad=r.bad, drops=last.drops-r.reference.drops if last else 0,
            live=time.monotonic()-r.last < 1))
        if pdp:
            meta["receivers"][-1].update(power_delay_profile(frames,factor))
        elif packet:
            meta["receivers"][-1]["packetRows"] = [
                [f.seq, ((anchor-f.tx_us)&0xffffffff)/1000] for f in reversed(frames)]
    if pdp:
        meta.update(delayNs=25 if width==128 else 50,taps=width,pdp=True)
        return meta,b""
    data = np.asarray(layers)
    if cir:
        meta.update(delayNs=25 if width==128 else 50,taps=width,limits=[60,180])
        scaled=np.empty_like(data)
        scaled[:,0]=254+data[:,0]*(254/60)
        scaled[:,1]=127+data[:,1]*(127/180)
        return meta,np.nan_to_num(np.clip(np.rint(scaled),0,254),nan=255).astype(np.uint8).tobytes()
    if iq:
        limits = [128, 128]
    else:
        phase = np.abs(data[:, 1])
        valid = phase[np.isfinite(phase)]
        auto = max(1, int(np.ceil(np.percentile(valid, 98)))) if len(valid) else 180
        manual = min(3600, max(1, int(fixed))) if fixed.isascii() and fixed.isdigit() and len(fixed)<=4 else None
        limits = [6, manual or (auto if align else 180)]
    meta["limits"] = limits
    scaled = np.clip(np.rint(127 + data*(127/np.array(limits)[None, :, None, None])), 0, 254)
    return meta, np.nan_to_num(scaled, nan=255).astype(np.uint8).tobytes()


class Monitor:
    def __init__(self, args):
        self.args = args
        self.closed = threading.Event()
        self.lease = 0
        self.paused = False
        self.receivers = None
        self.state = "等待页面"
        self.error = ""

    def wanted(self):
        return not self.closed.is_set() and not self.paused and time.monotonic() < self.lease

    def run(self):
        while not self.closed.is_set():
            if not self.wanted():
                self.state = "已暂停" if self.paused else "等待页面"
                self.closed.wait(.12)
                continue
            self.state, self.error = "连接开发板", ""
            try:
                with connect(self.args) as (tx, receivers, _):
                    self.receivers = receivers
                    refresh = 0
                    start = time.monotonic()
                    while self.wanted():
                        now = time.monotonic()
                        if now >= refresh:
                            command(tx, "TX START 10")
                            refresh = now + 4
                        for r in receivers:
                            if r.error or now-max(start, r.last) > 4:
                                raise RuntimeError(f"{r.name} · {r.error or '未收到 CSI'}")
                        self.state = "双路接收中" if all(now-r.last < 1 for r in receivers) else "等待双路 CSI"
                        self.closed.wait(.08)
            except Exception as exc:
                self.state, self.error = "重新连接", str(exc)
                self.closed.wait(1.5)


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, mime="application/json", status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.path == "/":
            self.reply((ROOT/"index.html").read_bytes(), "text/html;charset=utf-8")
        elif self.path == "/api/status":
            m = self.server.monitor
            self.reply(json.dumps(dict(state=m.state, error=m.error, paused=m.paused,
                      received=[r.count for r in m.receivers or []])).encode())
        else:
            self.send_error(404)

    def do_POST(self):
        m = self.server.monitor
        url = urlsplit(self.path)
        allowed = {f"http://{host}:{self.server.server_port}" for host in ("localhost", "127.0.0.1")}
        if self.headers.get("Origin") not in allowed:
            return self.send_error(403)
        if url.path in ("/api/start", "/api/pause"):
            m.paused = url.path.endswith("pause")
            return self.reply(b"{}")
        if url.path != "/api/frame":
            return self.send_error(404)
        m.lease = time.monotonic()+6
        receivers = m.receivers
        meta, pixels = render(receivers, parse_qs(url.query)) if receivers else ({}, b"")
        meta.update(state=m.state, paused=m.paused, error=m.error, period=m.args.period, tx=m.args.tx)
        self.reply(json.dumps(meta).encode()+b"\n"+pixels, "application/octet-stream")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    parser = options()
    parser.add_argument("--http-port", type=int, default=8768)
    args = parser.parse_args()
    monitor = Monitor(args)
    with ThreadingHTTPServer(("127.0.0.1", args.http_port), Handler) as server:
        server.monitor = monitor
        worker = threading.Thread(target=monitor.run, daemon=True)
        worker.start()
        print(f"http://127.0.0.1:{args.http_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            monitor.closed.set()
            worker.join(timeout=6)
