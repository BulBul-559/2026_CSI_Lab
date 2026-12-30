"""Reconstruction diagnostics with a serial double. Never issue a second shot."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from tools.acceptance import iq_first as first
from tools.acceptance.iq_anchor import read_trace
from tools.acceptance.iq_build_bench import BALANCE_TAIL, PRIORITY_TAIL

TAIL = PRIORITY_TAIL
# Window 7 straddles a bank boundary. The first sample in slot 0 uses job 0,
# 6016 pairs past target. Guard equality and used equality can overlap.
PACKED = "@IFIRST 1 17 PACKED 114688 7 0 0 6016 7530 55 7584"
RAW = "@IFIRST 1 17 RAW 179455 24 15615 -1 -1 -1 -1 -1"
NONE = "@IFIRST 1 17 NONE -1 -1 -1 -1 -1 -1 -1 -1"


def _item(step=25):
    index = max(0, min(step - 9, 15))
    t = 125056 + sum(TAIL[:index])
    ready = t - 120 if step == 25 else t + 5
    item = {
        "anchor": True,
        "verified": False,
        "raw": b"",
        "error": "capture failed",
        "receipt": (
            f"IQ8CHAIN 179456 step {step} ready 46420 63862 dma 63861 stop 179458 "
            f"cycles 2153557 missing 1 check 0 signature {int(step == 25)} bytes 32256 17920 "
            "edges 16136 32263 48391 64709 tail 56427 third 79852 66 80780 "
            "fourth 93992 57 94409 fifth 105953 67 106185 sixth 116142 55 116429 "
            f"job {t} {TAIL[index]} {ready} primed 0 staged 4 14592 8 18432 status ESP_OK crc 00000000"
        ),
    }
    lines = []
    target = 125056
    for i, length in enumerate(TAIL):
        state = "DONE" if step > i + 9 else "FAIL" if step == i + 9 else "SKIP"
        ready = (
            target - 120 if state == "DONE" else target + 5 if state == "FAIL" else 0
        )
        slack = str(target - ready) if ready else "NA"
        edge = target + 12 if state == "DONE" else 0
        expected = 2 * (length + 32)
        size = expected if state == "DONE" else 0
        lines.append(
            f"@ITRACE 1 {step} {i} {state} {target} {length} {ready} {slack} {edge} {size} {expected} 0"
        )
        target += length
    receiver = Mock(model="C5")
    receiver.line.side_effect = lines
    read_trace(receiver, item, TAIL)
    assert len(item["trace"]) == 16
    return item


@pytest.mark.parametrize(("line", "step"), [(PACKED, 25), (RAW, 25), (NONE, 17)])
def test_frozen_trace_one_request_and_replay(line, step):
    receiver = Mock(model="C5")
    receiver.line.return_value = line
    item = _item(step)
    original = deepcopy(item)
    assert first.observation(item, TAIL, 17) == {"status": "missing"}
    first.collect(receiver, item, TAIL, 17)
    first.collect(receiver, item, TAIL, 17)
    receiver.send.assert_called_once_with("IFIRST")
    receiver.line.assert_called_once_with(0.3)
    assert item == {**original, "first_anomaly": line}
    item.pop("raw")  # _save_receivers clears the binary field before writing JSON
    observed = first.observation(item, list(TAIL), 17)
    assert observed["status"] == "bound"
    if line == PACKED:
        assert observed == {
            "status": "bound",
            "source": "PACKED",
            "index": 114688,
            "j": 7,
            "slot": 0,
            "job": 0,
            "offset": 6016,
            "used": 7530,
            "matches": 55,
            "expected": 7584,
        }
    else:
        assert observed["source"] == ("NONE" if line == NONE else "RAW")
        assert all(
            observed[k] is None
            for k in ("job", "offset", "used", "matches", "expected")
        )
        assert observed["index"] == (None if line == NONE else 179455)


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        ("ERR IFIRST EMPTY", "IFIRST_EMPTY"),
        ("malformed private echo", "IFIRST_INVALID"),
        (TimeoutError("private"), "IFIRST_TIMEOUT"),
        (OSError("private"), "IFIRST_IO"),
        (PACKED.replace("1 17", "1 18"), "IFIRST_INVALID"),
    ],
)
def test_optional_query_never_leaks_wire_or_blocks_recovery(reply, code):
    receiver = Mock(model="C5")
    receiver.line.side_effect = [reply]
    item = _item()
    before = deepcopy(item)
    first.collect(receiver, item, TAIL, 17)
    first.collect(receiver, item, TAIL, 17)
    receiver.send.assert_called_once_with("IFIRST")
    assert item == {**before, "first_anomaly_error": code}
    assert first.observation(item, TAIL, 17) == {"status": "rejected"}


def test_skip_success_unrelated_or_incomplete_trace():
    item = _item()
    receiver = Mock(model="C5")
    for change in (
        {"anchor": False},
        {"verified": True},
        {"model": "S31"},
        {"raw": b"data"},
        {"file": "partial"},
        {"trace": item["trace"][:15]},
        {"trace_error": "dropped"},
        {"receipt": item["receipt"].replace("check 0", "check 1")},
        {"receipt": item["receipt"].replace("179456", "163840")},
        {"receipt": "DATA 179456 12345678 90 1 8973 179454"},
    ):
        candidate = {**item, **change}
        first.collect(receiver, candidate, TAIL, 17)
        assert "first_anomaly_error" not in candidate
    first.collect(receiver, item, BALANCE_TAIL, 17)
    first.collect(receiver, item, TAIL, 0)
    receiver.model = "S31"
    first.collect(receiver, item, TAIL, 17)
    assert receiver.mock_calls == []


def test_second_check_round_window_slot_source_job_and_counters():
    item = _item()
    for line in (
        PACKED + " ",
        PACKED.replace("1 17", "1 18"),
        PACKED.replace(" 7 ", " 8 "),
        PACKED.replace(" 7 0 0 ", " 7 1 0 "),
        PACKED.replace(" 7 0 0 ", " 7 0 2 "),
        PACKED.replace("6016", "6017"),
        PACKED.replace("7530", "0"),
        PACKED.replace("7530", "7585"),
        PACKED.replace("55", "0"),
        PACKED.replace("55", "7585"),
        PACKED.replace("7584", "7583"),
        "@IFIRST 1 17 RAW 114688 7 0 -1 -1 -1 -1 -1",
        RAW.replace("179455", "179456"),
        RAW.replace(" 24 ", " 25 "),
        RAW.replace("-1", "0", 1),
        NONE.replace("-1", "0", 1),
    ):
        assert first.observation({**item, "first_anomaly": line}, TAIL, 17) == {
            "status": "rejected"
        }
    item["first_anomaly"] = PACKED
    assert first.observation(item, TAIL, 18) == {"status": "rejected"}
    for key, value in (
        ("edge", 112000),
        ("expected", 0),
        ("bytes", 0),
        ("index", True),
        ("length", 30),
        ("target", 100),
        ("ready", 1),
        ("slack", 0),
        ("staged", 1),
        ("state", "FAIL"),
    ):
        wrong = deepcopy(item)
        wrong["trace"][2][key] = value
        assert first.observation(wrong, TAIL, 17) == {"status": "rejected"}
    for old, new in (
        ("missing 1", "missing 0"),
        ("signature 1", "signature 0"),
        ("116429", "114688"),
        ("job 179200", "job 179201"),
    ):
        changed = {**item, "receipt": item["receipt"].replace(old, new)}
        assert first.observation(changed, TAIL, 17) == {"status": "rejected"}
    assert first.observation({**_item(17), "first_anomaly": PACKED}, TAIL, 17) == {
        "status": "rejected"
    }
