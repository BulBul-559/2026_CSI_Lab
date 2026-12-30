"""Offline checks for fixed-board routes, RAM readout and incomplete recordings."""

import base64
import tempfile
import unittest
import zlib

from experiments.legacy.modes import HEAD
from experiments.legacy.station_core import Hub
from experiments.legacy.transport import unpack_frame


class RouteTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.h = Hub(root.name)
        self.addCleanup(self.h.db.close)
        self.cfg = {
            "src": 2,
            "rx": [0, 1],
            "ch": 11,
            "mode": 4,
            "force": 0,
            "period": 10000,
            "path": "ethernet",
        }
        self.push("A")
        self.push("B")

    def push(self, name, **fields):
        ports = {"0": "COM13", "2": "COM8"} if name == "A" else {"1": "COM3"}
        info = {"eth": {"ok": True}} if name == "A" else {}
        data = {
            "node": name,
            "ports": ports,
            "version": 2,
            "info": info,
            "session": "connected",
            "gen": self.h.cfg and self.h.cfg["gen"],
            "rows": {},
            "crc": {"0": 0, "1": 0},
        }
        return self.h.action("push", dict(data, **fields))

    def test_routes(self):
        for path in ["usb", "ethernet"]:
            self.h.start(dict(self.cfg, path=path))
            self.assertEqual(self.h.cfg["owners"], {"0": "A", "1": "B"})
            self.assertEqual(self.h.cfg["txNode"], "A")
            self.assertEqual(
                self.h.cfg["txPort"], "COM8" if path == "usb" else "169.254.195.90"
            )
            self.h.start(dict(self.cfg, path=path, cache=[1]))
            self.assertEqual(self.h.cfg["owners"], {"0": "A", "1": "A"})
            self.assertEqual(self.h.cfg["ports"]["1"], "ESP-NOW")
        for kw in [
            {"path": "air", "cache": [1]},
            {"rx": [0], "cache": [1]},
            {"src": 0, "rx": [1]},
        ]:
            with self.assertRaises(ValueError):
                self.h.start(dict(self.cfg, **kw))
        self.push("A", info={})
        with self.assertRaises(ValueError):
            self.h.start(self.cfg)

    def begin(self):
        self.h.start(dict(self.cfg, cache=[0]))
        self.push("A", burst={"phase": "就绪", "boards": {"0": {"capacity": 128}}})
        self.push("B")
        task = self.h.action("task", {"name": "offline", "bs": [0, 0, 0]})["id"]
        args = {
            "gen": self.h.cfg["gen"],
            "task": task,
            "name": "test",
            "xyz": {"0": [0] * 3, "1": [1] * 3},
        }
        with self.assertRaises(ValueError):
            self.h.record(dict(args, n=129))
        self.h.record(dict(args, n=1))
        return self.h.shot["id"]

    def test_mixed(self):
        arm = self.begin()
        row = [
            1,
            10000,
            4,
            490,
            11,
            0,
            -42,
            0,
            base64.b64encode(bytes(490)).decode(),
            0,
            -95,
        ]
        self.push("B", arm=arm, rows={"1": [row]})
        self.push("A", arm=arm, rows={"0": [row]}, burst={"phase": "已回传"})
        self.assertEqual(self.h.action("state", {})["points"][0]["n"], 1)

    def test_incomplete(self):
        self.push("A", arm=self.begin(), burst={"phase": "已回传"})
        self.assertIsNone(self.h.shot)
        self.assertFalse(self.h.action("state", {})["points"])

    def test_reconnect(self):
        self.push("B", arm=self.begin(), session="new")
        self.assertIsNone(self.h.shot)
        self.assertFalse(self.h.action("state", {})["points"])

    def test_frame(self):
        raw = (
            HEAD.pack(b"C5IQ", 33, 12, 300, 0, 490, 4, 11, 0, 0, -42)
            + bytes([161])
            + bytes(490)
        )
        data = raw + zlib.crc32(raw).to_bytes(4, "little")
        self.assertEqual(unpack_frame(data, 33)[-1], -95)
        with self.assertRaises(ValueError):
            unpack_frame(data, 34)
        with self.assertRaises(ValueError):
            unpack_frame(data[:-1], 33)
