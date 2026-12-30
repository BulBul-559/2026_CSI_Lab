"""Compile the original packetizer and lease checks against local stubs, no ESP-IDF."""

import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from csi_lab.hardware.iq_stream import HEADER, PACKET, PAIRS, PAYLOAD, RATE

SOURCE = Path(__file__).resolve().parents[1] / "firmware/iq_stream"
CC = shutil.which("gcc")

STUBS = r"""
#include "s31_stream.h"
#include <assert.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef void *TaskHandle_t, *esp_eth_handle_t;
#define UART_NUM_0 0
static int64_t now = 1000;
static const char *incoming;
static int64_t esp_timer_get_time(void) { return now; }
static int uart_read_bytes(int port, uint8_t *bytes, int size, int ticks) {
    if (!incoming) return 0;
    int len = strlen(incoming);
    assert(len <= size);
    memcpy(bytes, incoming, len);
    incoming = NULL;
    return len;
}
static void xTaskNotifyGive(TaskHandle_t t) {}
static void vTaskDelay(int n) { now += 1000; }
"""

SENDER_STUBS = r"""
#include <setjmp.h>
#define ESP_OK 0
#define ESP_ERR_NO_MEM 1
#define pdTRUE 1
#define portMAX_DELAY -1
typedef int esp_err_t;
static jmp_buf done;
static int count, retry, stall, wakeups;
static int64_t calls[32];
static esp_err_t setup_link(void) { return ESP_OK; }
static void vTaskDelete(void *p) { abort(); }
static void ulTaskNotifyTake(int clear, int timeout) {
    if (wakeups++) longjmp(done, 1);
}
static void esp_rom_delay_us(unsigned us) { assert(us <= 34); now += us; }
static esp_err_t esp_eth_transmit(esp_eth_handle_t eth, void *p, size_t n) {
    if (count == 1 && retry) {
        --retry;
        return ESP_ERR_NO_MEM;
    }
    assert(count < 32 && p == ring[(base + count) % SLOTS].bytes);
    calls[count++] = now;
    now += (count == 4 && stall) ? 156 : 3;
    return ESP_OK;
}
"""

SENDER_TEST = r"""
static void batch(unsigned n) {
    count = wakeups = 0;
    base = tail;
    sent = 0;
    head = base + n;
    if (!setjmp(done)) sender(NULL);
    assert(tail == head && sent == count);
}
int main(void) {
    ring = calloc(SLOTS, sizeof(*ring));
    assert(ring);
    now = 5000000001LL;
    batch(30);
    assert(count == 30 && !tx_failed && calls[0] == 5000000001LL);
    for (int i = 1; i < count; ++i) {
        assert(calls[i] - calls[0] == (i * 672 + 19) / 20);
    }
    // Restart on a new epoch immediately, exercise ring wrap, retry and stall.
    int64_t start = now;
    retry = 8;
    stall = 1;
    batch(25);
    assert(!tx_failed && count == 25 && calls[0] == start && !retry);
    for (int i = 1; i < count; ++i) assert(calls[i] - calls[i-1] >= 20);
    assert(calls[24] == start + (24 * 672 + 19) / 20);
    retry = 100;
    batch(3);
    assert(tx_failed && count == 1 && retry > 0);
    free(ring);
}
"""

TEST = r"""
static unsigned arm(const char *line) {
    link_mbps = 1000;
    challenge = 7;
    expires = now + 500;
    return st_prepare(line);
}
int main(int argc, char **argv) {
    assert(argc == 2);
    ring = calloc(SLOTS, sizeof(*ring));
    assert(ring);
    assert(!arm("STSTART 00000007 ffffffffffff 1"));
    assert(!arm("STSTART 0000000e 020000001123 9"));
    assert(!arm("STSTART 00000007 020000001123 11"));
    assert(!arm("STSTART 00000007 020000001123 1x"));
    assert(arm("STSTART 00000007 020000001123 10") == 199999968);
    assert(!st_prepare("STSTART 00000007 020000001123 10"));
    assert(!st_poll());
    uint8_t block[4032];
    for (unsigned i = 0; i < sizeof(block); i++) block[i] = i;
    assert(!st_stage(block, 4030));
    assert(!head);
    assert(!st_stage(block + 4030, 2));
    st_publish();
    assert(head == 3);
    FILE *out = fopen(argv[1], "wb");
    assert(out && fwrite(ring, sizeof(*ring), 3, out) == 3);
    fclose(out);
    for (unsigned i = 0; i < 9; ++i) {
        assert(!st_stage(block, sizeof(block)));
        st_publish();
    }
    assert(!strcmp(st_stage(block, sizeof(block)), "RING_FULL") && head == 30);
    now += 1500000;
    incoming = "STKEEP 00000007\n";
    assert(!st_poll());
    now += 900000;
    assert(!st_poll());
    now += 1150000;
    assert(!strcmp(st_poll(), "LEASE"));
    tail = head;
    assert(arm("STSTART 00000007 020000001123 1"));
    incoming = "STSTOP 00000007\n";
    assert(!strcmp(st_poll(), "CANCELLED"));
    assert(st_late("STKEEP 00000007") && !st_late("STKEEP 00000008"));
    free(ring);
}
"""


@pytest.mark.skipif(not CC, reason="可选本机 C 编译器不可用")
def test_native_sender_cadence_and_bounded_catchup(tmp_path):
    source = (SOURCE / "s31_stream.c").read_text(encoding="utf-8")
    declarations = source[
        source.index("enum { SLOTS") : source.index("static void on_link")
    ]
    sender = source[
        source.index("static void sender(") : source.index("static void ipv4_udp")
    ]
    path, exe = tmp_path / "sender.c", tmp_path / "sender.exe"
    path.write_text(
        STUBS + declarations + SENDER_STUBS + sender + SENDER_TEST, encoding="utf-8"
    )
    subprocess.run(
        [CC, "-I", str(SOURCE), "-std=c11", "-O2", str(path), "-o", str(exe)],
        timeout=30,
        check=True,
    )
    subprocess.run([str(exe)], timeout=10, check=True)


@pytest.mark.skipif(not CC, reason="可选本机 C 编译器不可用")
def test_native_ethernet_wire_and_watchdog(tmp_path):
    source = (SOURCE / "s31_stream.c").read_text(encoding="utf-8")
    # Exercise production functions without GPIOs, the Ethernet task or driver setup.
    pure = (
        source[source.index("enum { SLOTS") : source.index("static void on_link")]
        + source[source.index("static void ipv4_udp") : source.index("void st_info")]
        + source[source.index("static bool address") :]
    )
    path, exe, out = tmp_path / "bench.c", tmp_path / "bench.exe", tmp_path / "frames"
    path.write_text(STUBS + pure + TEST, encoding="utf-8")
    subprocess.run(
        [CC, "-I", str(SOURCE), "-std=c11", "-O2", str(path), "-o", str(exe)],
        timeout=30,
        check=True,
    )
    subprocess.run([str(exe), str(out)], timeout=10, check=True)
    wire = out.read_bytes()
    stride = 42 + PACKET
    assert len(wire) == 3 * stride
    for i in range(3):
        data = wire[i * stride : (i + 1) * stride]
        assert data[:6] == bytes.fromhex("020000001123")
        assert data[12:14] == b"\x08\x00"
        assert data[14:18] == b"\x45\x00\x05\x7c"
        assert data[22:24] == bytes((1, 17))
        assert data[26:34] == bytes([169, 254, 195, 90, 169, 254, 195, 89])
        total = sum(struct.unpack("!10H", data[14:34]))
        assert total % 65535 == 0
        assert struct.unpack("!4H", data[34:42]) == (55031, 55031, PACKET + 8, 0)
        first = PAIRS * i
        assert HEADER.unpack_from(data, 42) == (
            b"ESR2",
            2,
            8,
            7,
            RATE,
            first,
            1000 + first // 20,
        )
        assert data[42 + HEADER.size :] == bytes(
            (i * PAYLOAD + j) % 256 for j in range(PAYLOAD)
        )
