"""Run the built UI against a single-use loopback Hub and an empty archive."""

import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

web = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(web.parent))
from simulator import simulate

from csi_lab.app import create_app


def run():
    if not (web / "dist/index.html").exists():
        raise SystemExit("Run npm run build first")
    with tempfile.TemporaryDirectory() as root, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        code = secrets.token_urlsafe(24)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(root, code), proxy_headers=False, log_level="warning"
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                if not thread.is_alive():
                    raise RuntimeError("Hub startup failed")
                time.sleep(0.05)
            else:
                raise TimeoutError("Hub startup")
            with simulate(server.config.app.state.store):
                return subprocess.run(
                    [
                        "node",
                        "node_modules/@playwright/test/cli.js",
                        "test",
                        *sys.argv[1:],
                    ],
                    cwd=web,
                    check=False,
                    env={**os.environ, "LAB_TEST_URL": url, "LAB_TEST_CODE": code},
                ).returncode
        finally:
            server.should_exit = True
            thread.join()


if __name__ == "__main__":
    sys.exit(run())
