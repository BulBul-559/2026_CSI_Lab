import unittest
import zlib
from types import SimpleNamespace

from experiments.legacy.modes import HEAD, Lab
from experiments.legacy.multi_view import LabFrame
from experiments.legacy.viewer import render


class NoiseTest(unittest.TestCase):
    def test_firmware_versions(self):
        def packet(nf):
            h = HEAD.pack(
                b"C4IQ" if nf is None else b"C5IQ", 9, 1, 20, 0, 106, 1, 11, 0, 0, -55
            )
            data = h + (b"" if nf is None else bytes([nf & 255])) + b"xy" * 53
            return data + zlib.crc32(data).to_bytes(4, "little")

        lab = Lab()
        lab.gen = 9
        lab.crc[0] = 0
        lab.ports[0] = SimpleNamespace(in_waiting=0, read=lambda n: b"")
        for noise, expected in [(None, None), (-92, 37), (0, None), (-128, None)]:
            lab.buf[0] = bytearray(b"junk" + packet(noise))
            (row,) = lab.read(0, with_noise=True)
            self.assertEqual(row[8], b"xy" * 53)
            self.assertEqual(row[10], noise)
            f = LabFrame(1, 20, 0, 0, row[6], False, row[8], noise)
            r = SimpleNamespace(rows=[f], reference=f, name="A", last=0, count=1, bad=0)
            m, _ = render([r], {})
            self.assertEqual(m["receivers"][0]["snr"], expected)
        self.assertEqual(lab.crc[0], 0)
        lab.buf[0] = bytearray(packet(None) + packet(-93))
        self.assertEqual([len(r) for r in lab.read(0)], [10, 10])
