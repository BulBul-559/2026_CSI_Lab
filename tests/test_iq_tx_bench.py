"""Host-compiled CSI reference source. Hooks replace time, Wi-Fi and home."""

import shutil
import struct
import subprocess
from pathlib import Path

import pytest

DUAL = Path(__file__).resolve().parents[1] / "firmware" / "dual"
MAC = "020000000003"
BOOT = "0123456789abcdef"
TAG = bytes(range(32)).hex()
KEY = f"{BOOT} {MAC} 1"
SLOTS = "1000 2000 3500 4500 7000"
PREP = f"IPREP {KEY} {TAG} 11 5000 1000 {SLOTS}"
PREPC = PREP.replace("IPREP ", "IPREPC ")
GO = f"IGO {KEY}"
STOP = f"ISTOP {KEY}"
NEXT = PREP.replace(KEY, KEY[:-1] + "2").replace(TAG, "ff" * 32)


@pytest.fixture(scope="module")
def bench(tmp_path_factory):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("Host GCC unavailable")
    work = tmp_path_factory.mktemp("iq-tx")
    driver = work / "mock.c"
    driver.write_text(
        r"""
#include "iq_tx.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

static const int64_t origin=4294967000LL;
static int64_t t;
static bool busy, fail_send, fail_home, guard, measured, inline_callback;
static int64_t now_us(void) {return origin+t;}
static bool claim(void) {return !busy;}
static bool home(void) {puts("HOME");return !fail_home;}
static bool submit(const iq_tx_frame_t *frame, int64_t latest, iq_tx_submission_t *call) {
    assert(now_us()<=latest && iq_tx_reserved());
    if (guard) return false;
    if (measured) t+=3;
    call->enter_us=now_us();
    if (inline_callback) {
        t+=7;
        assert(iq_tx_sent(true));
    }
    if (measured) t+=20;
    call->return_us=now_us();
    if (fail_send) return false;
    const uint8_t *bytes=(const uint8_t*)frame;
    printf("WIRE ");
    for(size_t i=0;i<sizeof(*frame);i++) printf("%02x",bytes[i]);
    printf("\n");
    return true;
}
int main(void) {
    const uint8_t mac[6]={2,0,0,0,0,3};
    iq_tx_init(mac,"0123456789abcdef",(iq_tx_hooks_t){now_us,claim,submit,home});
    char line[384], out[256];
    while(fgets(line,sizeof(line),stdin)) {
        line[strcspn(line,"\r\n")]=0;
        if (!strncmp(line,"time ",5)) {
            int64_t next=atoll(line+5);
            assert(next>=t);
            t=next;
        } else if (!strcmp(line,"poll")) iq_tx_poll();
        else if (!strcmp(line,"ack") || !strcmp(line,"nack")) {
            if(!iq_tx_sent(line[0]=='a')) puts("NOT_TX");
            iq_tx_poll();
        } else if (!strcmp(line,"busy")) busy=true;
        else if (!strcmp(line,"guard")) guard=true;
        else if (!strcmp(line,"measured")) measured=true;
        else if (!strcmp(line,"inline")) inline_callback=true;
        else if (!strcmp(line,"send_fail")) fail_send=true;
        else if (!strcmp(line,"home_fail")) fail_home=true;
        else if (!strcmp(line,"stop")) iq_tx_cancel();
        else if (!strcmp(line,"urgent")) printf("URGENT %d\n",iq_tx_urgent(1000));
        else if (iq_tx_command(line,out,sizeof(out))) fputs(out,stdout);
        else puts("CSI");
    }
    return 0;
}
""",
        encoding="ascii",
    )
    binary = work / "fake.exe"
    subprocess.run(
        [
            cc,
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(DUAL),
            str(driver),
            str(DUAL / "iq_tx.c"),
            "-o",
            str(binary),
        ],
        timeout=30,
        check=True,
    )

    def run(*commands):
        lines = subprocess.run(
            [str(binary)],
            input="\n".join(commands) + "\n",
            text=True,
            capture_output=True,
            timeout=5,
            check=True,
        ).stdout.splitlines()
        frames = [
            struct.unpack("<4sBBBBI6s32s", bytes.fromhex(x[5:]))
            for x in lines
            if x.startswith("WIRE ")
        ]
        return [x for x in lines if not x.startswith("WIRE ")], frames

    return run


@pytest.mark.parametrize("prep,first", [(PREP, 6000), (PREPC, 6010)])
def test_latency_records_driver_times_independent_of_callback_order(bench, prep, first):
    commands = [
        prep,
        "ILAT 0",
        "measured",
        "inline",
        "time 500",
        GO,
        "poll",
        f"time {first + 500}",
        "ILAT 1",
        "poll",
        "poll",
    ]
    for offset in (1000, 2500, 3500, 6000):
        commands += [f"time {first + 500 + offset}", "poll", "poll"]
    commands += [
        "time 16000",
        "ISTAT",
        "ITIME 0",
        "ILAT 0",
        "ILAT 1",
        "ILAT 1",
        "ILAT 5",
        "ILAT 6",
        "ILAT -1",
        "ILAT 0 extra",
        NEXT,
        "ILAT 0",
    ]
    replies, frames = bench(*commands)
    assert len(frames) == 6
    assert replies[:4] == [f"@{prep.split()[0]} 1", "@ERR BUSY", "@IGO 1", "@ERR BUSY"]
    assert replies[4:] == [
        "HOME",
        "@ISTAT 1 done 6 6 6 - home",
        "@ITIME 1 0 R 0 0 0 0 10 1",
        "@ILAT 1 0 3 30 10",
        *[f"@ILAT 1 1 {first + 3} {first + 30} {first + 10}"] * 2,
        f"@ILAT 1 5 {first + 6003} {first + 6030} {first + 6010}",
        "@ERR INDEX",
        "@ERR INDEX",
        "@ERR SYNTAX",
        "@IPREP 2",
        "@ERR BUSY",
    ]


@pytest.mark.parametrize("action,timing", [("guard", "-1 -1"), ("send_fail", "3 23")])
def test_latency_driver_failure_is_distinct_from_unattempted_send(
    bench, action, timing
):
    replies, frames = bench(
        PREP, "measured", action, GO, "ISTAT", "ITIME 0", "ILAT 0", "ILAT 1"
    )
    assert not frames
    assert replies[-4:] == [
        "@ISTAT 1 failed 0 0 6 SEND home",
        "@ITIME 1 0 R 0 0 0 -1 -1 -1",
        f"@ILAT 1 0 {timing} -1",
        "@ILAT 1 1 -1 -1 -1",
    ]


def test_latency_read_neither_dispatches_nor_changes_timeout_or_reuse(bench):
    replies, frames = bench(
        PREPC,
        "measured",
        GO,
        "time 4001",
        "ILAT 0",
        "ISTAT",
        "ILAT 0",
        "ILAT 5",
        NEXT,
        "time 16000",
        "ack",
        "ILAT 0",
        NEXT,
        STOP[:-1] + "2",
        "ILAT 0",
    )
    assert len(frames) == 1
    assert replies[2:] == [
        "@ERR BUSY",
        "@ISTAT 1 failed 1 0 6 TIMEOUT isolated",
        "@ILAT 1 0 3 23 -1",
        "@ILAT 1 5 -1 -1 -1",
        "@ERR BUSY",
        "HOME",
        "@ILAT 1 0 3 23 16000",
        "@IPREP 2",
        "HOME",
        "@ISTOP 2",
        "@ILAT 2 0 -1 -1 -1",
    ]


def test_pending_and_completed_grant_is_single_use(bench):
    times = (0, 6000, 7000, 8500, 9500, 12000)
    kinds = "RADVDB"
    slots = (0, 0, 1, 0, 2, 0)
    events = [PREP, PREP, "ISTAT", GO, GO, "urgent", "time 100", "ack", "urgent"]
    for target in times[1:]:
        events += [f"time {target}", "poll", f"time {target + 100}", "ack"]
    events += ["ISTAT", "time 15000", "ISTAT", GO, PREP]
    events += [f"ITIME {i}" for i in range(6)]
    replies, frames = bench(*events)
    assert replies == [
        "@IPREP 1",
        "@IPREP 1",
        "@ISTAT 1 ready 0 0 6 - held",
        "@IGO 1",
        "@IGO 1",
        "URGENT 1",
        "URGENT 0",
        "@ISTAT 1 active 6 6 6 - held",
        "HOME",
        "@ISTAT 1 done 6 6 6 - home",
        "@IGO 1",
        "@ERR STALE",
    ] + [
        f"@ITIME 1 {i} {kinds[i]} {slots[i]} {i} {t} {t} {t + 100} 1"
        for i, t in enumerate(times)
    ]
    assert frames == [
        (
            b"IQB1",
            ord(kinds[i]),
            11,
            slots[i],
            i,
            1,
            bytes.fromhex(MAC),
            bytes.fromhex(TAG),
        )
        for i in range(6)
    ]


def test_single_anchor_and_new_round(bench):
    only_anchor = PREP.replace(SLOTS, "0 0 0 0 0")
    replies, frames = bench(
        "INFO",
        "MINFO",
        "ack",
        GO,
        only_anchor,
        NEXT,
        GO,
        "time 4000",
        "ack",
        "time 14999",
        "ISTAT",
        "time 15000",
        "ISTAT",
        "ITIME 1",
        NEXT.replace("ff" * 32, TAG),
        NEXT,
        GO,
        "ISTAT",
    )
    assert replies == [
        "CSI",
        "CSI",
        "NOT_TX",
        "@ERR STALE",
        "@IPREP 1",
        "@ERR BUSY",
        "@IGO 1",
        "@ISTAT 1 active 1 1 1 - held",
        "HOME",
        "@ISTAT 1 done 1 1 1 - home",
        "@ERR INDEX",
        "@ERR STALE",
        "@IPREP 2",
        "@ERR STALE",
        "@ISTAT 2 ready 0 0 6 - held",
    ]
    assert len(frames) == 1


@pytest.mark.parametrize(
    "command",
    [
        PREP.replace(TAG, "00" * 32),
        PREP.replace(TAG, TAG[:-1]),
        PREP.replace(TAG, TAG.upper()),
        PREP.replace(BOOT, "0" * 16),
        PREP.replace(MAC, "020000000004"),
        PREP.replace(KEY, KEY[:-1] + "0"),
        PREP.replace(KEY, KEY[:-1] + "2147483648"),
        PREP.replace(" 11 ", " 6 "),
        PREP.replace(" 5000 ", " 4999 "),
        PREP.replace(" 5000 ", " 500001 "),
        PREP.replace(" 1000 1000 ", " 999 1000 "),
        PREP.replace(" 1000 1000 ", " 30001 1000 "),
        PREP.replace(SLOTS, "999 0 0 0 0"),
        PREP.replace(SLOTS, "1000 0 1999 0 0"),
        PREP.replace(SLOTS, "0 0 0 7401 0"),
        PREP + " extra",
        PREP + " " * 100,
        PREP + " ",
        PREP.replace("11 5000", "11  5000"),
    ],
)
def test_invalid_identity_or_plan_never_transmits(bench, command):
    replies, frames = bench(command, GO, "ISTAT")
    assert not frames
    assert replies[0].startswith("@ERR ")
    assert replies[1:] == ["@ERR STALE", "@ISTAT 0 idle 0 0 0 - home"]


def test_duplicate_does_not_extend_lease(bench):
    replies, frames = bench(
        PREP,
        "time 985000",
        PREP,
        GO,
        "time 1000000",
        GO,
        "ISTAT",
        PREP,
    )
    assert not frames
    assert replies == [
        "@IPREP 1",
        "@IPREP 1",
        "@ERR EXPIRED",
        "HOME",
        "@ERR EXPIRED",
        "@ISTAT 1 failed 0 0 6 EXPIRED home",
        "@ERR STALE",
    ]


def test_refuse_busy_or_failed_send(bench):
    assert bench("busy", PREP, GO) == (["@ERR BUSY", "@ERR STALE"], [])
    assert bench(PREP, "send_fail", GO, GO, "ISTAT") == (
        [
            "@IPREP 1",
            "@ERR SEND",
            "HOME",
            "@ERR SEND",
            "@ISTAT 1 failed 0 0 6 SEND home",
        ],
        [],
    )


@pytest.mark.parametrize("stop", [STOP, "stop"])
def test_cancel_when_slot_due_never_queues_another_frame(bench, stop):
    replies, frames = bench(
        PREP, GO, "ack", "time 6000", stop, "poll", "time 15000", "ISTAT"
    )
    assert len(frames) == 1
    assert replies[-2:] == ["HOME", "@ISTAT 1 stopped 1 1 6 STOP home"]


def test_missing_callback_isolates_until_drained(bench):
    replies, frames = bench(PREP, GO, "time 15000", "ISTAT", NEXT, "ack", "ISTAT", NEXT)
    assert len(frames) == 1
    assert replies == [
        "@IPREP 1",
        "@IGO 1",
        "@ISTAT 1 failed 1 0 6 TIMEOUT isolated",
        "@ERR BUSY",
        "HOME",
        "@ISTAT 1 failed 1 1 6 TIMEOUT home",
        "@IPREP 2",
    ]


@pytest.mark.parametrize(
    ("events", "fault", "sent", "acked"),
    [
        (["time 4001", "ack"], "LATE_ACK", 1, 1),
        (["nack"], "NACK", 1, 0),
        (["ack", "time 6201", "poll"], "LATE", 1, 1),
        (["ack", "time 6000", "send_fail", "poll"], "SEND", 1, 1),
        (["ack", "time 6200", "poll", "time 6501", "ack"], "LATE_ACK", 2, 2),
    ],
)
def test_slip_or_nack_cancels_remaining_schedule(bench, events, fault, sent, acked):
    replies, frames = bench(PREP, GO, *events, "time 15000", "ISTAT")
    assert len(frames) == sent
    assert replies[-2:] == ["HOME", f"@ISTAT 1 failed {sent} {acked} 6 {fault} home"]


def test_home_failure_quarantines_source(bench):
    anchor = PREP.replace(SLOTS, "0 0 0 0 0")
    replies, frames = bench(anchor, GO, "ack", "home_fail", "time 15000", "ISTAT", NEXT)
    assert len(frames) == 1
    assert replies[-3:] == ["HOME", "@ISTAT 1 failed 1 1 1 HOME isolated", "@ERR BUSY"]


@pytest.mark.parametrize("shift", [0, 345, 4000])
def test_reference_callback_moves_only_following_targets_once(bench, shift):
    events = [
        PREPC,
        PREPC,
        PREP,
        "time 800",
        GO,
        GO,
        f"time {800 + shift}",
        "ack",
        "ack",
        "ITIME 0",
        "ITIME 1",
    ]
    targets = (6000, 7000, 8500, 9500, 12000)
    for t in targets:
        actual = 800 + shift + t
        events += [
            f"time {actual - 1}",
            "poll",
            f"time {actual}",
            "poll",
            f"time {actual + 100}",
            "ack",
        ]
    events += [
        f"time {800 + shift + 14999}",
        "ISTAT",
        f"time {800 + shift + 15000}",
        "ISTAT",
        "ITIME 5",
        GO,
        PREPC,
    ]
    replies, frames = bench(*events)
    assert [chr(f[1]) for f in frames] == list("RADVDB")
    assert replies == [
        "@IPREPC 1",
        "@IPREPC 1",
        "@ERR STALE",
        "@IGO 1",
        "@IGO 1",
        "NOT_TX",
        f"@ITIME 1 0 R 0 0 0 0 {shift} 1",
        f"@ITIME 1 1 A 0 1 {shift + 6000} -1 -1 -1",
        "@ISTAT 1 active 6 6 6 - held",
        "HOME",
        "@ISTAT 1 done 6 6 6 - home",
        f"@ITIME 1 5 B 0 5 {shift + 12000} {shift + 12000} {shift + 12100} 1",
        "@IGO 1",
        "@ERR STALE",
    ]


@pytest.mark.parametrize(
    ("steps", "reason", "queued", "acked", "target"),
    [
        (("time 4001", "ack"), "LATE_ACK", 1, 1, 6000),
        (("time 300", "nack"), "NACK", 1, 0, 6000),
        (("time 4001", "poll", "ack"), "TIMEOUT", 1, 1, 6000),
        (("time 300", "ack", "time 6501", "poll"), "LATE", 1, 1, 6300),
        (
            ("time 300", "ack", "time 6500", "poll", "time 6801", "ack"),
            "LATE_ACK",
            2,
            2,
            6300,
        ),
    ],
)
def test_reference_callback_keeps_all_failure_cutoffs(
    bench, steps, reason, queued, acked, target
):
    replies, frames = bench(PREPC, GO, *steps, "time 20000", "ISTAT", "ITIME 1", GO)
    assert len(frames) == queued
    assert f"@ISTAT 1 failed {queued} {acked} 6 {reason} home" in replies
    assert replies[-2].startswith(f"@ITIME 1 1 A 0 1 {target} ")


def test_shift_cannot_extend_authorization_or_restart_after_stop(bench):
    replies, frames = bench(
        PREPC,
        "time 984999",
        PREPC,
        GO,
        "time 985000",
        "ack",
        "time 991000",
        "poll",
        "time 1000000",
        "ISTAT",
        GO,
    )
    assert len(frames) == 1 and "@ISTAT 1 failed 1 1 6 EXPIRED home" in replies
    replies, frames = bench(
        PREPC,
        GO,
        "time 4000",
        "ack",
        "time 10000",
        STOP,
        "time 15000",
        "ISTAT",
        "time 19000",
        "ISTAT",
        GO,
    )
    assert len(frames) == 1
    assert "@ISTAT 1 stopped 1 1 6 STOP held" in replies
    assert "@ISTAT 1 stopped 1 1 6 STOP home" in replies
    replies, frames = bench(
        PREP, PREPC, GO, "time 300", "ack", "time 6000", "poll", "ITIME 1"
    )
    assert len(frames) == 2 and "@ERR STALE" in replies
    assert replies[-1] == "@ITIME 1 1 A 0 1 6000 6000 -1 -1"
