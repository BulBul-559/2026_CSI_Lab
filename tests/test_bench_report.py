"""P01 acceptance accounting with synthetic reports only. No Hub or Agent."""

import json
import sys

import bench_report as bench
import pytest

from csi_lab.capacity import RANGE_FIRMWARE


def base_sample(i, path="usb", period=10, count=100):
    devices = {}
    boards = {}
    for role in ("tx", "A", "B"):
        link = path if role == "tx" else "cache"
        fw = RANGE_FIRMWARE
        boards[role] = {"path": link, "fw": fw, "build": role, "protocols": [3]}
        devices[role] = {
            "path": link,
            "info": {
                "firmware": fw,
                "build_id": role,
                "physical_id": role,
                "protocols": [3],
            },
        }
    n = 120 if count == 100 else 1200
    driver = {
        "window": 16,
        "protocol": "RANGE",
        "lanes": {r: {"verified": n, "total": n, "prefix": n} for r in "AB"},
        "retries": 0,
        "bridge": {"timeouts": 0},
    }
    return {
        "id": f"{i:04}-{path}-{period}-{count}",
        "series": "formal",
        "software": "test",
        "boards": boards,
        "hardware": True,
        "capture": True,
        "warmup": i < 3,
        "path": path,
        "channel": 11,
        "mode": 4,
        "rx": "double",
        "period": period,
        "count": count,
        "window": 16,
        "trace": {
            "state": "completed",
            "target_count": count,
            "config": {
                "channel": 11,
                "mode_id": 4,
                "phy": "HE SU",
                "bandwidth_hz": 20_000_000,
                "period_us": period * 1000,
            },
            "devices": devices,
            "agents": [{"transfer": {"driver": driver}}],
            "drain_ms": 99_999 if i < 3 else 1000,
        },
        "verified": {
            "selected": count,
            "counts": {"A": n, "B": n},
            "payload_bytes": n * 2 * 490,
        },
    }


@pytest.fixture
def parse(monkeypatch, tmp_path):
    def replay(root, data, *, formal):
        assert formal
        assert root == tmp_path
        return sum(data["verified"]["counts"].values())

    monkeypatch.setattr(bench, "verify", replay)
    return lambda d: bench.report(tmp_path / "report.json", p01=True, data=d)


@pytest.fixture
def matrix(parse):
    return [
        parse(sample(i, path, period, count))
        for path in ("usb", "ethernet")
        for count in (100, 1024)
        for period in (10, 50)
        for i in range(33)
    ]


def test_eight_cells_order_and_unrounded_limits(matrix):
    # 30 timings, ranks 15 and 29. Warmups and the slowest must not affect P95.
    for i, r in enumerate(matrix[3:33], 1):
        r["drain_ms"] = 3500 if i <= 15 else 5000 if i < 30 else 6000
    result = bench.assess_p01(matrix[::-1])
    assert result["passed"] and len(result["cells"]) == 8
    first = result["cells"][0]
    assert (first["attempts"], first["warmups"], first["success"]) == (30, 3, 30)
    assert (first["p50_ms"], first["p95_ms"], first["max_ms"]) == (3500, 5000, 6000)
    assert first["successful_totals"] == {
        "frames": 7200,
        "selected": 3000,
        "payload": 7200 * 490,
        "timeouts": 0,
        "retries": 0,
    }
    matrix[31]["drain_ms"] += 0.001
    assert not bench.assess_p01(matrix)["passed"]
    matrix[31]["drain_ms"] = 5000
    matrix[17]["drain_ms"] += 0.001
    assert not bench.assess_p01(matrix)["passed"]


def test_missing_samples_and_warmup_order(matrix):
    assert not bench.assess_p01(matrix[33:])["passed"]
    assert not bench.assess_p01(matrix[1:])["passed"]
    assert not bench.assess_p01(matrix + matrix[:1])["passed"]
    short = bench.assess_p01(matrix[:-1])
    assert not short["passed"] and short["cells"][-1]["p95_ms"] is None
    matrix[0]["warmup"], matrix[3]["warmup"] = False, True
    assert not bench.assess_p01(matrix)["passed"]


def test_no_driver_failure_stays_in_denominator(matrix, parse):
    d = sample(33)
    for field in ("trace", "verified", "boards"):
        del d[field]
    d["error"] = "discovery failed"
    result = bench.assess_p01(matrix + [parse(d)])
    first = result["cells"][0]
    assert not result["passed"] and first["bad"] == [d["id"][:13]]
    assert first["success_rate"] == 30 / 31
    matrix[0]["error"] = "failed warmup"
    assert not bench.assess_p01(matrix)["passed"]


@pytest.mark.parametrize("field", ["software", "series", "boards", "rig"])
def test_builds_and_series_never_pool(matrix, field):
    for r in matrix[18:33]:
        r[field] = {"A": {"build": "other"}} if field == "boards" else "other"
    groups = bench.summarize(matrix[:33])
    assert [g["success"] for g in groups] == [15, 15]
    assert all(g["p95_ms"] is None for g in groups)
    result = bench.assess_p01(matrix)
    assert not result["passed"] and result["cells"][0].get("p95_ms") is None


def test_observed_protocol_paths_and_workload(parse):
    d = sample(10, count=1024)
    assert parse(d)["replayed"] == 2400
    d["verified"]["counts"]["A"] -= 1
    assert "2400" in parse(d)["error"]
    d = sample(10)
    d["trace"]["devices"]["A"]["info"]["protocols"] = [1, 2, 3]
    assert parse(d)["error"]
    d = sample(10)
    d["trace"]["devices"]["tx"]["path"] = "ethernet"
    assert parse(d)["error"]
    d = sample(10)
    d["trace"]["agents"][0]["transfer"]["driver"]["lanes"]["B"]["total"] += 1
    assert parse(d)["error"]
    d = sample(10)
    d["trace"]["config"]["period_us"] = 50_000
    assert parse(d)["error"]


def test_missing_bridge_stats_and_bad_replay_cannot_be_waived(
    matrix, parse, monkeypatch
):
    matrix.extend(parse(sample(i)) for i in range(33, 102))
    d = sample(102)
    d["trace"]["agents"][0]["transfer"]["driver"]["bridge"] = None
    record = parse(d)
    assert record["timeouts"] is None and record["invalid_evidence"]
    result = bench.assess_p01(matrix + [record])
    assert result["cells"][0]["success_rate"] == 0.99 and not result["passed"]

    def corrupt(*args, **kwargs):
        raise ValueError("digest mismatch")

    monkeypatch.setattr(bench, "verify", corrupt)
    record = parse(sample(102))
    assert record["error"] == "replay: digest mismatch"
    assert not bench.assess_p01(matrix + [record])["passed"]


def test_cli_requires_exact_series_and_rejects_injection(tmp_path, monkeypatch, capsys):
    d = sample(10)
    folder = tmp_path / "lab-backups" / "bench" / d["id"]
    folder.mkdir(parents=True)
    del d["verified"]["payload_bytes"]
    path = folder / "report.json"
    path.write_text(json.dumps(d))
    for name, code in [("formal", 1), (d["id"][:5], 2)]:
        monkeypatch.setattr(
            sys,
            "argv",
            ["bench_report", "--reports-dir", str(folder.parent), "--p01", name],
        )
        with pytest.raises(SystemExit) as exc:
            bench.main()
        assert exc.value.code == code
    result = json.loads(capsys.readouterr().out)
    assert not result["p01"]["passed"] and result["samples"][0]["error"]
    path.write_text(json.dumps({**d, "fault": "once"}))
    monkeypatch.setattr(
        sys,
        "argv",
        ["bench_report", "--reports-dir", str(folder.parent), "--p01", "formal"],
    )
    with pytest.raises(SystemExit) as exc:
        bench.main()
    assert exc.value.code == 2


def sample(i, path="usb", period=10, count=100):
    return control(i, "double", "formal", path=path, period=period, count=count)


def control(i, rx="mixed", series="base", **kwargs):
    d = base_sample(i, **kwargs)
    key = f"{series}-{rx}-{d['id']}"
    d.update(id=key, rx=rx, series=series, software=f"release-{series}", visit=False)
    t, v = d["trace"], d["verified"]
    duration = 99_999 if i < 3 else 1000 if series != "next" else 1100
    t.update(
        run_id=f"run-{key}",
        package_id=f"pkg-{key}",
        trace_id=f"trace-{key}",
        recording_ns=1,
        draining_ns=2,
        finalizing_ns=3,
        committed_ns=2 + duration * 1_000_000,
        drain_ms=duration,
        matched=d["count"],
    )
    links = {"tx": d["path"], **bench.RECEIVERS[rx]}
    t["config"].update(
        tx_path=d["path"],
        tx_device_id="tx",
        fmt=4,
        length=490,
        secondary=0,
        ltf="auto",
        rx=[
            {"role": r, "device_id": r, "path": p}
            for r, p in links.items()
            if r != "tx"
        ],
    )
    if rx == "single":
        del t["devices"]["B"], d["boards"]["B"], v["counts"]["B"]
    for role, link in links.items():
        slots = 0 if role == "tx" else 1228
        d["boards"][role].update(path=link, slots=slots)
        t["devices"][role].update(
            path=link,
            node_id="local",
            device_id=role,
            firmware_id={"tx": 2, "A": 0, "B": 1}[role],
        )
        t["devices"][role]["info"]["slots"] = slots
    t["lanes"] = [{"role": r, "record_count": n} for r, n in v["counts"].items()]
    agent = t["agents"][0]
    agent.update(node_id="local", type="drain", error="")
    agent["transfer"]["trace_id"] = t["trace_id"]
    driver = agent["transfer"]["driver"]
    if rx == "wired":
        driver.clear()
        driver.update(protocol="wired", requests=0, retries=0, frames=0, expected=0)
    elif rx == "double":
        driver.update(
            frames=sum(v["counts"].values()), expected=sum(v["counts"].values())
        )
    else:
        del driver["lanes"]["B"]
        driver.update(frames=v["counts"]["A"], expected=v["counts"]["A"])
    v.update(
        matched=d["count"],
        manifest_sha256=f"manifest-{key}",
        payload_bytes=sum(v["counts"].values()) * 490,
    )
    return d


@pytest.fixture
def read_control(tmp_path, monkeypatch):
    def replay(root, d, *, formal):
        assert formal
        return sum(d["verified"]["counts"].values())

    monkeypatch.setattr(bench, "verify", replay)
    return lambda d: bench.report(
        tmp_path / "report.json", check=False, controls=True, data=d
    )


@pytest.fixture
def comparisons(read_control):
    return [
        read_control(control(i, rx, series))
        for series in ("base", "next")
        for rx in bench.CONTROLS
        for i in range(33)
    ]


def compare(records):
    return bench.assess_controls(records, "base", "next")


def test_control_percentiles_exact_10_percent(comparisons):
    # Only the very slowest measured attempt lies above the nearest rank P95.
    comparisons[-1]["drain_ms"] = 12_000
    result = compare(comparisons[::-1])
    assert result["passed"] and len(result["cells"]) == 3
    for cell in result["cells"]:
        assert cell["baseline"]["p95_ms"] == 1000
        assert cell["candidate"]["p95_ms"] == cell["p95_limit_ms"] == 1100
        assert cell["change_pct"] == 10
    comparisons[-2]["drain_ms"] += 0.000001
    result = compare(comparisons)
    assert not result["passed"]
    assert result["cells"][-1]["issues"] == ["P95 regression above 10%"]


def test_control_cell_sets_and_sample_requirements(comparisons, read_control):
    assert not compare([r for r in comparisons if r["rx"] != "wired"])["passed"]
    assert not compare(comparisons[:-1])["passed"]
    extras = [
        read_control(
            control(i, "single", series, path="ethernet", period=50, count=1024)
        )
        for series in ("base", "next")
        for i in range(33)
    ]
    assert not compare(comparisons + extras[:33])["passed"]
    assert compare(comparisons + extras)["passed"]
    comparisons[1]["warmup"], comparisons[3]["warmup"] = False, True
    assert not compare(comparisons)["passed"]


@pytest.mark.parametrize(
    "field", ["id", "run_id", "trace_id", "package_id", "manifest_sha256"]
)
def test_control_duplicate_between_series(comparisons, field):
    comparisons[-1][field] = comparisons[1][field]
    assert not compare(comparisons)["passed"]


def test_control_no_pooling_software_boards_or_firmware(comparisons):
    comparisons[-1]["software"] = "other"
    assert not compare(comparisons)["passed"]
    comparisons[-1]["software"] = comparisons[-2]["software"]
    for field in ("physical", "build"):
        for r in comparisons[-33:]:
            r["boards"]["B"][field] = "other"
        assert not compare(comparisons)["passed"]
        for r in comparisons[-33:]:
            r["boards"]["B"][field] = comparisons[50]["boards"]["B"][field]


def test_failed_attempt_and_broken_evidence(comparisons, read_control, monkeypatch):
    d = control(102)
    for field in ("boards", "trace", "verified"):
        del d[field]
    d["error"] = "attempt unfinished"
    comparisons.append(read_control(d))
    assert not compare(comparisons)["passed"]
    comparisons.extend(read_control(control(i)) for i in range(33, 102))
    result = compare(comparisons)
    assert result["passed"] and result["cells"][0]["baseline"]["success_rate"] == 0.99
    monkeypatch.setattr(bench, "verify", lambda *a, **kw: 1)
    comparisons[50] = read_control(control(17))
    assert comparisons[50]["invalid_evidence"]
    assert not compare(comparisons)["passed"]


@pytest.mark.parametrize(
    "invalid",
    [
        {"hardware": False},
        {"fault": "once"},
        {"suppressed": []},
        {"visit": True},
        {"remote_rx": 0},
        {"remote_rx": 1},
        {"slow_remote_ack": True},
        {"locations": {}},
        {"delayed_acks": 0},
        {"rx": "double"},
        {"path": "air"},
        {"rx": "wired", "path": "ethernet"},
        {"window": 8},
        {"mode": 1},
        {"warmup": "false"},
    ],
)
def test_control_excludes_other_experiments(read_control, invalid):
    with pytest.raises(ValueError, match="fault-free"):
        read_control({**control(3), **invalid})


def test_control_rejects_false_success_and_mismatched_trace(read_control):
    d = control(3)
    t = d["trace"]
    driver = t["agents"][0]["transfer"]["driver"]
    for obj, field, bad in [
        (d, "error", "postcheck failed"),
        (d["verified"], "selected", 0),
        (t, "drain_ms", 1.0),
        (t, "failure", "cancelled"),
        (t, "agents", t["agents"] * 2),
        (t["devices"]["B"], "node_id", "other"),
        (t["devices"]["A"]["info"], "protocols", [1, 2, 3]),
        (t["config"]["rx"][1], "path", "cache"),
        (t["lanes"][1], "record_count", 5),
        (driver, "frames", 0),
        (driver["lanes"]["A"], "verified", 5),
    ]:
        old = obj.get(field)
        obj[field] = bad
        assert read_control(d)["invalid_evidence"], field
        obj[field] = old
    d = control(3, "wired")
    d["trace"]["agents"][0]["transfer"]["driver"]["requests"] = 1
    assert read_control(d)["invalid_evidence"]


def test_control_checks_local_agent_and_sealed_raw_receipts(monkeypatch):
    d = control(3, "single")
    t = d["trace"]
    t.update(frame_epoch=7, session_id="session")
    package = {
        "package_id": t["package_id"],
        "run_id": t["run_id"],
        "status": "pending_review",
        "ended_at": "done",
    }
    block = {
        "sha256": "block",
        "source_index": 0,
        "chunk_no": 0,
        "record_count": 120,
        "size_bytes": 1000,
    }
    end = {
        "chunk_count": 1,
        "record_count": 120,
        "cache_count": 120,
        "crc_errors": 0,
        "end_reason": "complete",
    }
    item = {
        "item_id": "item",
        "package_id": t["package_id"],
        "role": "A",
        "chunk_count": 1,
        "record_count": 120,
        "summary": json.dumps(end),
    }
    manifest = {
        "package_id": t["package_id"],
        "errors": {},
        "run": {"run_id": t["run_id"], "frame_epoch": 7},
        "session": {"session_id": "session", "config": json.dumps(t["config"])},
        "devices": [
            {"role": r, "mapping": json.dumps(dev)} for r, dev in t["devices"].items()
        ],
        "chunks": {"A": [block]},
        "items": [item],
    }
    agent = {
        "name": "PC-A",
        "capabilities": json.dumps({"driver": d["software"], "readout_protocol": 3}),
    }
    rows = {
        "session": {"state": "closed", "fault": None},
        "local": agent,
        "item": {"summary": item["summary"]},
    }
    monkeypatch.setattr(bench, "one", lambda cx, sql, key: rows[key])
    monkeypatch.setattr(bench.tracing, "report", lambda cx, key: t.copy())
    blocks = {"A": [block.copy()]}

    def check():
        bench.verify_formal_archive(None, d, package, manifest, blocks)

    check()
    for obj, key, bad in [
        (agent, "name", "remote"),
        (item, "summary", "{}"),
        (block, "sha256", "other"),
        (package, "status", "incomplete"),
        (manifest, "errors", {"A": "CORRUPT"}),
    ]:
        old = obj[key]
        obj[key] = bad
        with pytest.raises(ValueError):
            check()
        obj[key] = old
    monkeypatch.setattr(bench.tracing, "report", lambda cx, key: {**t, "drain_ms": 10})
    with pytest.raises(ValueError, match="reported trace"):
        check()


def test_controls_cli_matches_whole_series_only(
    tmp_path, monkeypatch, capsys, read_control
):
    for name in ("base", "next", "next-remote"):
        d = control(0, series=name)
        if name == "next-remote":
            d["remote_rx"] = 0
        folder = tmp_path / "lab-backups" / "bench" / d["id"]
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps(d))
    for name, code in [
        ("next", 1),
        ("nex", 2),
        ("base", 2),
        ("next-remote", 2),
        (" ", 2),
    ]:
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "bench_report",
                "--reports-dir",
                str(folder.parent),
                "--controls",
                "base",
                name,
            ],
        )
        with pytest.raises(SystemExit) as exc:
            bench.main()
        assert exc.value.code == code
    output = json.loads(capsys.readouterr().out)
    assert not output["controls"]["passed"] and len(output["samples"]) == 2


def test_double_cache_binds_timing_and_origin(parse, matrix):
    for key in ("trace_id", "package_id", "manifest_sha256", "run_id"):
        rows = [*matrix]
        rows[4] = {**rows[4], key: rows[5][key]}
        result = bench.assess_p01(rows)
        assert not result["passed"] and any(
            "duplicate " + key in issue for issue in result["issues"]
        )
    d = sample(10)
    d["trace"]["drain_ms"] -= 1
    assert parse(d)["invalid_evidence"]
    d = sample(10)
    d["trace"]["devices"]["B"]["node_id"] = "different"
    assert parse(d)["invalid_evidence"]
    for change in (
        {"remote_rx": 0},
        {"slow_remote_ack": True},
        {"warmup": "true"},
        {"rx": "wired"},
        {"hardware": False},
    ):
        with pytest.raises(ValueError, match="fault-free"):
            parse({**sample(10), **change})
