"""P01 acceptance accounting with synthetic reports only. No Hub or Agent."""

import json
import sys

import bench_report as bench
import pytest

from csi_lab.capacity import RANGE_FIRMWARE


def sample(i, path="usb", period=10, count=100):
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
    def replay(root, data):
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

    def corrupt(*args):
        raise ValueError("digest mismatch")

    monkeypatch.setattr(bench, "verify", corrupt)
    record = parse(sample(102))
    assert record["error"] == "replay: digest mismatch"
    assert not bench.assess_p01(matrix + [record])["passed"]


def test_cli_requires_exact_series_and_rejects_injection(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "lab-backups" / "bench" / "example"
    folder.mkdir(parents=True)
    d = sample(10)
    del d["software"]
    path = folder / "report.json"
    path.write_text(json.dumps(d))
    for name, code in [("formal", 1), (d["id"][:5], 2)]:
        monkeypatch.setattr(sys, "argv", ["bench_report", "--p01", name])
        with pytest.raises(SystemExit) as exc:
            bench.main()
        assert exc.value.code == code
    result = json.loads(capsys.readouterr().out)
    assert not result["p01"]["passed"] and result["samples"][0]["error"]
    path.write_text(json.dumps({**d, "fault": "once"}))
    monkeypatch.setattr(sys, "argv", ["bench_report", "--p01", "formal"])
    with pytest.raises(SystemExit) as exc:
        bench.main()
    assert exc.value.code == 2
