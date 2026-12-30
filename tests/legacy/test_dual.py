import struct
import unittest
import zlib

import numpy as np

from experiments.legacy import radio, viewer


def packet(seq, stamp):
    tones = np.arange(106, dtype=np.int8).tobytes()
    raw = radio.WIRE.pack(seq, stamp, 100, 0, -40, 0, tones, 0)
    raw = b"DCS1" + raw[4:-4]
    return raw + struct.pack("<I", zlib.crc32(raw))


class DualTest(unittest.TestCase):
    def test_recovery(self):
        r = radio.Receiver(1, "USB")
        damaged = bytearray(packet(4, 5))
        damaged[31] ^= 1
        for b in b"DUALRX id=1 ch=11 seen=5\n" + damaged + packet(5, 6):
            r.feed(bytes([b]))
        self.assertEqual(r.bad, 1)
        self.assertEqual(r.rows[0].seq, 5)
        self.assertIn("seen=5", r.status)

    def test_wrap_and_pairing(self):
        a, b = radio.Receiver(1, "USB"), radio.Receiver(2, "UART")
        a.feed(packet(4, 0xFFFFFFFF - 16000) + packet(5, 5000))
        b.feed(packet(4, 0xFFFFFFFF - 16000) + packet(5, 5001))
        meta, data = viewer.render([a, b], {"slope": ["1"], "limit": ["25"]})
        self.assertEqual(meta["paired"], 1)
        self.assertEqual(meta["limits"], [6, 25])
        images = np.frombuffer(data, np.uint8).reshape(2, 2, 200, 53)
        self.assertTrue((images[:, :, 0] == 255).all())
        self.assertTrue((images[:, :, 2, 1] != 255).all())
        self.assertTrue((images[:, :, :, 26] == 255).all())
        _, data = viewer.render(
            [a, b], {"paired": ["0"], "mode": ["iq"], "align": ["0"]}
        )
        self.assertNotEqual(data[0], 255)

    def test_detrend(self):
        angles = np.angle(np.exp(1j * (viewer.TONE * 0.35 + 0.7)))[None, :]
        angles[0, 26] = np.nan
        flat = np.exp(1j * (angles - viewer.slopes(angles)))
        np.testing.assert_allclose(flat[np.isfinite(flat)], np.exp(0.7j), atol=1e-5)
