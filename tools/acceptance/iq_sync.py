"""Offline T10–12 protocol rehearsal: python -m tools.acceptance.iq_sync.

All clocks, reference frames and receiver observations are synthetic. No port
is opened and no existing lab-data directory is read.
"""

import json
from collections import Counter
from tempfile import TemporaryDirectory

from csi_lab.hardware.iq_sync import simulate_round
from csi_lab.iq_plans import Experiment, compile_plan
from csi_lab.signal.iq_sync import assess_round
from csi_lab.store import Store


def scenario(case, rounds=100, reverse=False):
    tx_ids, rx_ids = {
        "A": (["S31"], ["C5-A", "C5-B"]),
        "B": (["C5-A"], ["C5-B", "S31"]),
        "C": (["C5-A", "C5-B"], ["S31"]),
    }[case]
    if reverse:
        tx_ids.reverse()
    plan = {
        "kind": "iq",
        "source": "scheduled",
        "center_hz": 2462000000,
        "capture": {"rounds": rounds},
        "rx": [
            {
                "role": f"R{i}",
                "device": d,
                "location": f"U{i}",
                "profile": (
                    "c5-iq8-20m-179456"
                    if d.startswith("C5")
                    else "s31-iq8-20m-8257536"
                    if case == "B"
                    else "s31-iq8-20m-179456"
                ),
            }
            for i, d in enumerate(rx_ids, 1)
        ],
        "sync": {
            "method": "radio_ref",
            "required": "aligned" if len(rx_ids) > 1 else "same_event",
            "leader": tx_ids[0],
        },
        "tx_slots": [
            {
                "id": f"s{i + 1}",
                "device": d,
                "bs": f"B{i + 1}",
                "start_us": t,
                "budget_us": 1000,
                "frame": "test-he20",
            }
            for i, (d, t) in enumerate(zip(tx_ids, [2000, 4500]))
        ],
    }
    # Exercise the same profile, role, station, and timeline validation as a
    # user preview. No TestClient or application lifecycle services needed.
    with TemporaryDirectory() as root:
        db = Store(root)
        db.start()
        try:
            with db.transaction(True) as cx:
                cx.execute(
                    "INSERT INTO project VALUES('p','fixture','','','','',0,1,1,1)"
                )
                cx.execute(
                    "INSERT INTO scene_version VALUES('s','p',1,NULL,'room','{}',NULL,'{}',1)"
                )
                cx.execute("""INSERT INTO job(job_id,scene_version_id,name,scope,created_at,updated_at,
                        independent_layout,layout_locked,kind) VALUES('j','s','fixture','{"source":"scheduled"}',1,1,1,1,'iq')""")
                for table, prefix in [("location", "U"), ("tx_site", "B")]:
                    for i in (1, 2):
                        code = f"{prefix}{i}"
                        cx.execute(
                            f"INSERT INTO {table} VALUES(?,'s',?,?,0,1,'ground',NULL,'',1,'j',?)",
                            (code, code, i, i),
                        )
                for i, d in enumerate(["C5-A", "C5-B", "S31"]):
                    cx.execute(
                        "INSERT INTO device(device_id,firmware_id,model,label,created_at) VALUES(?,?,?,?,1)",
                        (d, i, "S31" if i == 2 else "C5", d),
                    )
                result, _, _ = compile_plan(
                    cx, Experiment(job_id="j", job_version=1, plan=plan)
                )
        finally:
            db.close()
    return plan, result


def observations(receipt):
    """Inject known test offsets and rate skew, keeping V independently editable."""
    result = {}
    for i, (key, config) in enumerate(receipt["receivers"].items()):
        if not config["triggered"]:
            continue

        def index(t, i=i, rate=config["sample_rate_hz"]):
            return round(t * rate / 1e6 * (1 + i * 20e-6) + i * 32)

        result[key] = {
            **config,
            "round_id": receipt["round_id"],
            "plan_hash": receipt["plan_hash"],
            "complete": True,
            "observations": [
                {
                    "event_id": e["event_id"],
                    "confidence": 1.0,
                    "ambiguous": False,
                    "first": index(e["air_us"]),
                    "end": index(e["air_us"] + e["duration_us"]),
                }
                for e in receipt["events"]
                if e["status"] == "sent"
            ],
        }
    return result


def exercise(case, rounds):
    plan, preview = scenario(case, rounds)
    counts = Counter()
    for n in range(1, rounds + 1):
        receipt = simulate_round(plan, preview, n)
        result = assess_round(receipt, observations(receipt))
        for condition in ("passed", "same_event", "aligned"):
            counts[condition] += int(result[condition])
    return {"rounds": rounds, **counts}


def main():
    results = {case: exercise(case, 100) for case in "ABC"}
    plan, preview = scenario("A", 10)
    faults = Counter()
    for n in range(1, 11):
        for fault in (
            "offline",
            "missing",
            "late",
            "delay",
            "forged",
            "silent",
            "duplicate",
        ):
            board = "S31" if fault == "silent" else "C5-B"
            receipt = simulate_round(plan, preview, n, faults={board: fault})
            result = assess_round(receipt, observations(receipt))
            faults[fault] += int(result["passed"] == (fault == "duplicate"))
    print(
        json.dumps(
            {
                "source": "synthetic",
                "hardware_verified": False,
                "normal_cases": results,
                "expected_fault_outcomes_of_10": faults,
            },
            indent=2,
        )
    )
    if any(x["passed"] != x["rounds"] for x in results.values()) or any(
        n != 10 for n in faults.values()
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
