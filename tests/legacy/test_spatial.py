import unittest
from types import SimpleNamespace

from experiments.legacy.radio import Frame
from experiments.legacy.spatial import differential


def rx(rows):
    return SimpleNamespace(
        rows=[
            Frame(seq, seq * 1000, 0, 0, -40, False, bytes(qi) * 53) for seq, qi in rows
        ]
    )


class PhaseTest(unittest.TestCase):
    def test_pair_rotation(self):
        a = rx([(1, (30, 0)), (2, (10, 10)), (3, (0, 30))])
        b = rx([(1, (0, 30)), (3, (0, 30))])
        d = differential([a, b])
        self.assertEqual(d["seq"], [1, 3])
        self.assertEqual(d["phase"], [90.0, 0.0])
        self.assertEqual(d["age"], [2.0, 0.0])
        self.assertEqual(d["clean"][0][0], 127)
        self.assertEqual(d["clean"][0][26], 255)
        self.assertEqual(differential([b, a])["phase"], [-90.0, 0.0])

    def test_invalid(self):
        a = rx([(1, (0, 0))])
        self.assertIsNone(differential([a, rx([])]))
        d = differential([a, a])
        self.assertEqual(d["phase"], [None])
        self.assertEqual(set(d["clean"][0]), {255})
