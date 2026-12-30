"""Local dual CSI monitor. Transmission is leased by the open page."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
from urllib.parse import urlsplit, parse_qs

from csi_lab.resources import ROOT
from csi_lab.signal.waveform import (
    BIN, CIR_LENGTH, ROWS, SPAN, TONE, cfr, cir_response, corrected,
    key, planes, power_delay_profile, render as _render, slopes,
)
from experiments.legacy.radio import command, connect, options


def render(receivers, query, width=53, factor=None, *, packet_limit=None):
    """Compatibility entry point for the early monitors."""
    return _render(receivers, query, width, factor, packet_limit=packet_limit, clock=time.monotonic)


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
