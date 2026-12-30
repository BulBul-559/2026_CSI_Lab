import base64
import tempfile
import unittest

from experiments.legacy.station_core import Hub


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.h = Hub(self.folder.name)
        self.addCleanup(self.h.db.close)
        self.gen = None
        for i in (0, 1):
            self.feed(i, [])
        self.h.action(
            "start",
            {"src": 2, "rx": [0, 1], "ch": 6, "mode": 4, "force": 0, "period": 10000},
        )
        self.gen = self.h.cfg["gen"]
        for i in (0, 1):
            self.feed(i, [1])
        self.task = self.h.action("task", {"name": "test", "bs": [1, 2, 3]})["id"]
        self.args = {
            "gen": self.gen,
            "task": self.task,
            "name": "p",
            "xyz": {"0": [1, 2, 3], "1": [4, 5, 6]},
            "n": 2,
        }

    def feed(self, i, seqs, arm=None, offset=0, session="ok"):
        k = str(i)
        rows = [
            [
                j,
                j * 10 + offset,
                4,
                490,
                6,
                0,
                -45,
                0,
                base64.b64encode(bytes([j]) * 490).decode(),
                0,
                -95,
            ]
            for j in seqs
        ]
        return self.h.action(
            "push",
            {
                "node": "pc" + k,
                "ports": {k: "COM" + k},
                "rows": {k: rows},
                "crc": {k: 0},
                "gen": self.gen,
                "arm": arm,
                "session": session,
            },
        )

    def test_pair_and_restart(self):
        self.h.action("record", self.args)
        arm = self.feed(0, [2])["arm"]
        self.feed(1, [2, 3], arm)
        self.feed(0, [3], arm, offset=1)
        self.feed(0, [4, 4, 6], arm)
        self.feed(1, [4, 6], arm)
        with self.assertRaises(ValueError):
            self.h.archive(1)
        other = Hub(self.folder.name)
        self.addCleanup(other.db.close)
        self.assertEqual(other.action("state", {})["points"][0]["status"], "review")
        other.action("save", {"id": 1})
        data = other.archive(1)
        self.assertEqual([f["0"][0] for f in data["frames"]], [4, 6])
        self.assertEqual(data["meta"]["xyz"], self.args["xyz"])
        self.assertEqual(base64.b64decode(data["frames"][0]["1"][8]), bytes([4]) * 490)
        with self.assertRaises(ValueError):
            other.action("discard", {"id": 1})

    def test_invalid(self):
        for kw in [{"gen": 0}, {"n": 1.5}, {"xyz": {"0": [1, 2, None]}}]:
            with self.assertRaises(ValueError):
                self.h.action("record", dict(self.args, **kw))
        self.h.action("record", self.args)
        with self.assertRaises(ValueError):
            self.h.action("stop", {})
        self.feed(0, [2], session="changed")
        self.assertIsNone(self.h.shot)
        self.assertFalse(self.h.action("state", {})["points"])

    def test_discard(self):
        self.h.action("record", self.args)
        arm = self.h.shot["id"]
        for i in (0, 1):
            self.feed(i, [2, 3], arm)
        self.h.action("discard", {"id": 1})
        self.assertFalse(self.h.action("state", {})["points"])

    def test_lease(self):
        self.h.lease = 0
        self.h.tick()
        self.assertIsNone(self.h.cfg)
        self.assertIsNone(self.h.mon.stream)
