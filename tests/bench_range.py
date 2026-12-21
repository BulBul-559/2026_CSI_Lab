"""Opt-in PC-A hardware bench. Fresh local Hub and on-disk archives per run.

From repository root: python -m tests.bench_range --hardware --path ethernet
The default action is read-only inspection. --trial and --capture drive real RF.
"""

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hub import auth, client, headers
from test_plans import publish
from test_scene import scene

from csi_lab import __version__, archive, objects, readout
from csi_lab.agent import Agent
from csi_lab.app import create_app
from csi_lab.board import discover
from csi_lab.frames import index_events
from csi_lab.listeners import listener
from csi_lab.nodes import node_app
from csi_lab.presence import poll
from csi_lab.store import one, uid


def checked(resp):
    if not resp.is_success:
        raise RuntimeError(f"{resp.status_code}: {resp.text[:350]}")
    return resp.json()


def write(hub, path, args, version=1):
    return checked(hub.post(path, headers=headers(uid(), version), json=args))


def wait(hub, route, test, seconds=18):
    until = time.monotonic() + seconds
    while True:
        value = checked(hub.get(route))
        if test(value):
            return value
        if time.monotonic() > until or value.get("state") in (
            "failed",
            "faulted",
            "interrupted",
            "recovering",
        ):
            raise RuntimeError(
                f"{route} {value.get('state')} {value.get('fault') or value.get('error') or value.get('failure')}"
            )
        time.sleep(0.15)


def inject_loss(stack, fault, out):
    """Test only. Suppress valid replies between the real bridge and decoder."""
    dropped = out["suppressed"] = []

    def receive(*args):
        for raw in readout.exchange(*args):
            if len(raw) >= readout.HEADER.size:
                header = readout.HEADER.unpack_from(raw)
                peer, index = header[2], header[8]
                if peer == 0 and (
                    (fault == "once" and index in (2, 13) and index not in dropped)
                    or (fault == "persistent" and index == 7)
                ):
                    dropped.append(index)
                    continue
            yield raw

    stack.enter_context(
        patch("csi_lab.board.Reader", partial(readout.Reader, rpc=receive))
    )


def pair_node(hub, node, name):
    code = write(hub, "access/invitations", {"name": name, "kind": "node"})["code"]
    return checked(node.post("pair", json={"code": code, "name": name, "protocol": 1}))


def remote_link(stack, hub, node, port):
    """One isolated node listener. Forward only the loopback port over SSH."""
    temp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="csi-link-")))
    cert, key, config = temp / "hub.pem", temp / "key.pem", temp / "openssl.cnf"
    config.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-config",
            str(config),
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-days",
            "1",
        ],
        check=True,
        capture_output=True,
    )
    stack.enter_context(
        listener(node_app(hub.app.state.store), "127.0.0.1", port, cert, key)
    )
    name = "MiniHost"
    credentials = pair_node(hub, node, name)
    node_id = credentials["node_id"]

    def disconnect():
        record = next(
            r for r in checked(hub.get("nodes"))["items"] if r["node_id"] == node_id
        )
        if not record["revoked_at"]:
            write(
                hub,
                f"nodes/{node_id}/revoke",
                {"interrupt": True, "reason": "双机隔离验证结束"},
                record["version"],
            )
            # Allow the remote process to see the revocation and close its
            # heartbeat connection before shutting down the TLS listener.
            if record["online"]:
                time.sleep(1)

    stack.callback(disconnect)
    credentials.update(name=name, url=f"https://127.0.0.1:{port}")
    handoff = temp / "link.zip"
    with ZipFile(handoff, "x") as bundle:
        bundle.write(cert, "hub.pem")
        bundle.writestr("node.json", json.dumps(credentials))
    print("MiniHost link (private, valid for this process only):", handoff, flush=True)
    return node_id


def verify_locations(devices, local_node, remote_node, remote_rx):
    expected = {0: "A", 1: "B", 2: "tx"}
    result = {}
    for board in devices:
        fid = board["firmware_id"]
        links = [link for link in board["links"] if link["available"]]
        if (
            fid not in expected
            or expected[fid] in result
            or len(links) != 1
            or links[0]["node_id"] != (remote_node if fid == remote_rx else local_node)
            or (fid != 2 and links[0]["path"] != "usb")
        ):
            raise RuntimeError("实板分配与指定接法不符，未试发")
        link = links[0]
        result[expected[fid]] = {
            "host": link["node_name"],
            "port": link["port"],
            "firmware_id": fid,
        }
    if set(result) != set(expected.values()):
        raise RuntimeError("缺少收发板，未试发")
    return result


def delay_ack(stack, remote_node, out):
    """Delay only this bench's remote PUT response, outside the DB transaction."""
    receive = archive.receive
    out["delayed_acks"] = 0

    def delayed(store, binding, *args):
        result = receive(store, binding, *args)
        if binding.node_id == remote_node:
            time.sleep(0.45)
            out["delayed_acks"] += 1
        return result

    stack.enter_context(patch.object(archive, "receive", delayed))


def start(stack, hub, opts, out):
    node = stack.enter_context(
        TestClient(node_app(hub.app.state.store), base_url="https://localhost/node/v1/")
    )
    remote_node = None
    if opts.remote_rx is not None:
        remote_node = remote_link(stack, hub, node, opts.node_port)
        if opts.slow_remote_ack:
            delay_ack(stack, remote_node, out)
    cred = pair_node(hub, node, "PC-A")
    node.headers["Authorization"] = "Bearer " + cred["token"]

    def call(path, data, headers=None, method="POST"):
        body = {"content": data} if isinstance(data, bytes) else {"json": data}
        return checked(node.request(method, path, headers=headers, **body))

    def scan():
        cache = {"double": (0, 1), "mixed": (0,), "single": (0,), "wired": ()}[opts.rx]
        return {
            "devices": discover(
                [0, 2]
                if opts.rx == "single"
                else [fid for fid in (0, 1, 2) if fid != opts.remote_rx],
                ethernet=opts.path == "ethernet",
                cache=cache,
                air=2 if opts.path == "air" else None,
            )
        }

    agent = Agent(call, cred["node_id"], scan()["devices"], scanner=scan, probe=poll)
    agent.driver.window = opts.window
    thread = threading.Thread(target=agent.run)
    thread.start()
    stack.callback(thread.join, 8)
    stack.callback(agent.exit.set)
    boards = wait(
        hub,
        "inventory",
        lambda inv: all(
            any(link.get("info") for link in d["links"])
            for d in inv["devices"]
            if d["firmware_id"] != 1 or opts.rx != "single"
        ),
        seconds=300 if remote_node else 18,
    )["devices"]
    if remote_node:
        out["locations"] = verify_locations(
            boards, cred["node_id"], remote_node, opts.remote_rx
        )
        print(out["locations"], flush=True)
    return [b["device_id"] for b in sorted(boards, key=lambda b: b["firmware_id"])]


def config(opts, ids):
    a, b, s = ids
    rx = [
        {
            "role": "A",
            "device_id": a,
            "movement": "fixed",
            "purpose": "reference" if opts.rx != "single" else "target",
        }
    ]
    if opts.rx != "single":
        rx.append({"role": "B", "device_id": b})
    return {
        "devices": {"tx_device_id": s, "rx": rx},
        "option": {
            "channel": opts.channel,
            "mode_id": opts.mode,
            "period_us": opts.period * 1000,
        },
    }


def plan(hub, spec, capture):
    sid = checked(scene(hub))["scene_version_id"]
    root = f"scenes/{sid}/"

    def points(route, n):
        return write(
            hub,
            root + route,
            {
                "items": [
                    {"code": str(i), "xyz_m": [i, 1, 1], "reference": "base"}
                    for i in range(n)
                ]
            },
        )["items"]

    tx = points("tx-sites", 1)
    loc = points("locations", 2)
    job = write(
        hub,
        root + "jobs",
        {
            "name": "链路验证 · 示例坐标",
            "tx_site_ids": [tx[0]["tx_site_id"]],
            "radio_options": [spec["option"]],
            "device_sets": [spec["devices"]],
        },
    )
    url = "jobs/" + job["job_id"] + "/"
    body = {
        "combinations": ["0.0.0"],
        "stations": [
            {
                "rx": [
                    {"role": d["role"], "location_id": loc[i]["location_id"]}
                    for i, d in enumerate(spec["devices"]["rx"])
                ]
            }
        ],
        "capture": capture,
    }
    body["preview_hash"] = checked(hub.post(url + "task-preview", json=body))[
        "preview_hash"
    ]
    task = write(hub, url + "tasks", body)["items"][0]
    checked(publish(hub, task))
    return task


def run(hub, spec, opts, out):
    check = write(
        hub, "checks", {**spec, "target_count": opts.count, "kind": "inspect"}
    )
    out["inspection"] = check["items"]
    profile = check.get("profile", {})
    out["boards"] = {
        role: {
            "path": b["path"],
            "fw": b["info"]["firmware"],
            "build": b["info"]["build_id"],
            "protocols": b["info"]["protocols"],
            "slots": b["info"]["slots"],
        }
        for role, b in profile.get("devices", {}).items()
    }
    if not check.get("can_trial"):
        raise RuntimeError(check["items"])
    if opts.trial:
        check = write(
            hub,
            "checks",
            {
                **spec,
                "target_count": opts.count,
                "kind": "trial",
                "confirm_trial": check["fingerprint"],
            },
        )
        result = wait(
            hub,
            "checks/" + check["device_check_id"],
            lambda v: v["state"] in ("passed", "failed", "expired", "recovering"),
            60,
        )
        out["trial"] = result["items"]
        with hub.app.state.store.transaction() as cx:
            for name in ("package", "run", "item"):
                if one(cx, "SELECT count(*) n FROM " + name)["n"]:
                    raise RuntimeError("试发产生了正式记录")
        if result["state"] != "passed":
            raise RuntimeError((result["state"], result["items"][-1]))
    if not opts.capture:
        return
    capture = {"target_count": opts.count, "settle_ms": 0}
    task = plan(hub, spec, capture)
    req = write(hub, "sessions", {"task_id": task["task_id"], "task_version": 2})
    sid = req["session_id"]
    ready = wait(hub, "sessions/" + sid, lambda v: v["state"] == "ready")
    plan_id = task["plan_version_id"]
    station = checked(hub.get("plans/" + plan_id + "/stations"))["items"][0]
    url = "stations/" + station["station_id"]
    args = {
        "session_id": sid,
        "generation": req["generation"],
        "plan_version_id": plan_id,
        "reason": "板卡回传测试 · 示例坐标",
        "capture": capture,
        "arrival": {
            "confirmed": True,
            "tx": {"source": "planned"},
            "rx": [{"role": r["role"], "source": "planned"} for r in station["rx"]],
        },
    }
    rec = write(hub, url + "/runs", args, checked(hub.get(url))["version"])
    url = "runs/" + rec["run_id"]
    out["progress"] = []

    def poll_run(v):
        live = v.get("transfer")
        if live:
            progress = out["progress"]
            if not progress or progress[-1]["verified"] != live["verified"]:
                progress.append(live)
        return v["state"] in ("completed", "failed", "cancelled", "interrupted")

    result = wait(hub, url, poll_run, 320)
    trace = out["trace"] = wait(
        hub,
        url + "/trace",
        lambda t: result["state"] != "completed" or t["committed_ns"] is not None,
    )
    if opts.fault == "persistent":
        store = hub.app.state.store
        with store.transaction() as cx:
            row = one(
                cx,
                """SELECT p.status,i.item_id,i.record_count,e.summary FROM package p
                JOIN item i USING(package_id) JOIN item_end e USING(item_id)
                WHERE p.run_id=? AND i.role='A'""",
                rec["run_id"],
            )
            if (
                not row
                or result["state"] != "interrupted"
                or row["status"] != "incomplete"
            ):
                raise RuntimeError("持续丢帧后未安全停止")
            stats = next(
                a["transfer"]["driver"] for a in trace["agents"] if a.get("transfer")
            )
            prefix = archive.read_lane(store, archive.chunks(cx, row["item_id"]))
            if (
                out["suppressed"] != [7] * 4
                or stats["retries"] != 3
                or stats["lanes"]["A"]["missing"] != [7]
                or row["record_count"] != 7
                or [f.source_index for f in prefix] != list(range(7))
                or json.loads(row["summary"])["end_reason"] != "readout_failed"
            ):
                raise RuntimeError("补读次数或失败前缀不符")
        out["verified"] = {"failed_safely": True, "prefix": len(prefix)}
        return
    if result["state"] != "completed":
        raise RuntimeError(trace["failure"])
    if opts.fault == "once":
        stats = next(
            a["transfer"]["driver"] for a in trace["agents"] if a.get("transfer")
        )
        if (
            sorted(out["suppressed"]) != [2, 13]
            or stats["retries"] != 2
            or stats["min_window"] != 8
        ):
            raise RuntimeError("缩窗或选择性重传不符合预期")
    write(
        hub, f"sessions/{sid}/stop", {"generation": req["generation"]}, ready["version"]
    )
    wait(hub, "sessions/" + sid, lambda v: v["state"] == "closed")
    out["verified"] = verify(hub, result, opts)


def verify(hub, result, opts):
    pid = result["package_id"]
    store = hub.app.state.store
    lanes = {}
    with store.transaction() as cx:
        package = one(cx, "SELECT * FROM package WHERE package_id=?", pid)
        manifest = one(
            cx, "SELECT * FROM asset WHERE asset_id=?", package["manifest_asset_id"]
        )
        content = json.loads(objects.load(store, manifest))
        recorded = one(
            cx, "SELECT * FROM asset WHERE asset_id=?", package["index_asset_id"]
        )
        expected = json.loads(objects.load(store, recorded))
        if recorded["sha256"] != content["index_sha256"]:
            raise RuntimeError("索引摘要不符")
        for item in result["items"]:
            lane = archive.read_lane(store, archive.chunks(cx, item["item_id"]))
            if len(lane) != item["record_count"] or not lane:
                raise RuntimeError("实收数量不符")
            lanes[item["role"]] = lane
        radio = json.loads(
            one(
                cx,
                "SELECT config FROM session WHERE session_id=?",
                result["session_id"],
            )["config"]
        )
    actual = index_events(
        lanes,
        target=opts.count,
        **{k: radio[k] for k in ("channel", "secondary", "fmt", "length")},
    )
    if actual != expected or actual["selected"] != opts.count:
        raise RuntimeError("回读不能复现正式窗口")
    return {
        "matched": actual["matched"],
        "selected": actual["selected"],
        "counts": {k: len(v) for k, v in lanes.items()},
        "manifest_sha256": manifest["sha256"],
        "index_sha256": recorded["sha256"],
        "payload_bytes": sum(len(f.qi) for v in lanes.values() for f in v),
    }


def visit(hub, opts, out):
    """Use the joint workflow with planned test coordinates, without issuing reviews."""
    from test_joint import save, six

    base, scope = six(hub, points=1)
    path = save(hub, base, {**scope, "review": "visit"})
    q = checked(hub.get(path))
    ro = checked(hub.get(path + "/inspect"))
    if not ro["can_start"]:
        raise RuntimeError(ro["lines"][0]["items"])
    token = uid()
    write(
        hub,
        path + "/start",
        {
            "token": token,
            "visit_id": ro["visit_id"],
            "fingerprint": ro["fingerprint"],
            "arrival": {
                "confirmed": True,
                "tx": {"source": "planned"},
                "rx": [{"role": r, "source": "planned"} for r in ("A", "B")],
            },
        },
        q["version"],
    )
    start = last = time.monotonic()
    while time.monotonic() - start < 210:
        q = checked(hub.get(path))
        if q["state"] != "running":
            break
        if time.monotonic() - last > 3:
            write(hub, path + "/lease", {"token": token})
            last = time.monotonic()
        time.sleep(0.25)
    out["attempts"] = checked(hub.get(path + "/attempts"))["items"]
    if q["state"] != "review" or q["pending"] != 6:
        raise RuntimeError((q["state"], q["fault"]))
    write(hub, path + "/pause", {"token": token})
    wait(hub, path, lambda x: not x["held"])
    result = out["verified"] = []
    for l in q["visits"][0]["lines"]:
        rec = checked(hub.get("runs/" + l["run_id"]))
        trace = checked(hub.get("runs/" + l["run_id"] + "/trace"))
        if (
            trace["station_id"] != l["station_id"]
            or trace["queue"]["line_id"] != l["line_id"]
        ):
            raise RuntimeError("队列明细归属不符")
        result.append(
            {
                **verify(hub, rec, opts),
                "trace": trace["trace_id"],
                "channel": trace["config"]["channel"],
                "mode": trace["config"]["mode_id"],
            }
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true", required=True)
    parser.add_argument(
        "--remote-rx",
        type=int,
        choices=(0, 1),
        help="MiniHost 接收板固件 ID，使用独立 HTTPS 回环端口",
    )
    parser.add_argument("--node-port", type=int, default=19871)
    parser.add_argument(
        "--slow-remote-ack",
        action="store_true",
        help="隔离双机短测中仅延后 MiniHost 原始块确认 450 ms",
    )
    parser.add_argument("--path", choices=["usb", "ethernet", "air"], default="usb")
    parser.add_argument(
        "--rx", choices=["wired", "double", "mixed", "single"], default="wired"
    )
    parser.add_argument("--channel", type=int, choices=[1, 6, 11], default=11)
    parser.add_argument("--mode", type=int, choices=[1, 4], default=4)
    parser.add_argument("--period", type=int, choices=[10, 50], default=10)
    parser.add_argument("--count", type=int, choices=[100, 1024], default=100)
    parser.add_argument("--trial", action="store_true")
    parser.add_argument("--capture", action="store_true")
    parser.add_argument(
        "--fault",
        choices=["once", "persistent"],
        help="仅在本机隔离测试中丢弃指定 RANGE 应答",
    )
    parser.add_argument(
        "--visit", action="store_true", help="一次到访，六个配置各录 100 对，集中待审"
    )
    parser.add_argument("--window", type=int, choices=[1, 2, 4, 8, 16], default=16)
    parser.add_argument("--series", help="本机实验分组，仅写入隔离报告")
    parser.add_argument("--warmup", action="store_true", help="将该轮标记为预热")
    opts = parser.parse_args()
    if opts.slow_remote_ack and (
        opts.remote_rx is None
        or not opts.capture
        or opts.count != 100
        or not opts.series
    ):
        parser.error("慢确认仅用于指定实验系列的双机 100 对录制")
    if opts.remote_rx is not None and (
        opts.path == "air"
        or opts.rx != "wired"
        or opts.visit
        or opts.warmup
        or not 1024 <= opts.node_port <= 65535
    ):
        parser.error("双机联调需要有线发射板、两个 USB 接收板和独立的非特权节点端口")
    if opts.fault and (
        not opts.capture
        or opts.trial
        or opts.rx != "double"
        or opts.window != 16
        or opts.count != 100
        or opts.warmup
    ):
        parser.error("故障注入仅用于默认窗口、双缓存、100 对的独立录制")
    if opts.visit and (
        opts.rx == "single"
        or opts.count != 100
        or opts.period != 10
        or opts.trial
        or opts.capture
    ):
        parser.error("--visit 使用双接收、100 对、10 ms 的独立队列")
    if opts.path == "air" and opts.rx != "wired":
        parser.error("无线发射必须走 USB 接收桥")
    root = Path(__file__).resolve().parents[1] / "lab-backups" / "bench" / uid()
    root.mkdir(parents=True)
    out = {"id": root.name, "software": __version__, **vars(opts)}
    # Keep an interrupted first attempt visible even if the process never
    # reaches finally. Only replace this marker once the JSON is complete.
    report = root / "report.json"
    report.write_text(
        json.dumps({**out, "error": "attempt unfinished"}), encoding="utf8"
    )
    print(root.name, flush=True)
    try:
        with ExitStack() as stack:
            if opts.fault:
                inject_loss(stack, opts.fault, out)
            code = uid()
            hub = stack.enter_context(client(create_app(root, code)))
            auth(hub, code)
            ids = start(stack, hub, opts, out)
            if opts.visit:
                visit(hub, opts, out)
            else:
                run(hub, config(opts, ids), opts, out)
                if opts.slow_remote_ack:
                    role = "AB"[opts.remote_rx]
                    remote = out["trace"]["devices"][role]["node_id"]
                    if not out["delayed_acks"] or not any(
                        a["node_id"] == remote
                        and (a.get("transfer") or {}).get("coalesced")
                        for a in out["trace"]["agents"]
                    ):
                        raise RuntimeError("未观察到远端积压合并，不能计作慢确认验证")
        print(
            out.get("boards"),
            out.get("verified"),
            out.get("trace", {}).get("drain_ms"),
            flush=True,
        )
    except Exception as exc:
        out["error"] = str(exc)[:480]
        raise
    finally:
        pending = root / "report.tmp"
        pending.write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf8"
        )
        pending.replace(report)


if __name__ == "__main__":
    main()
