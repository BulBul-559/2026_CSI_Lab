import unittest
from types import SimpleNamespace

import numpy as np

from experiments.legacy.radio import Frame
from experiments.legacy.viewer import cir_response, render


class CirTest(unittest.TestCase):
    def test_pdp_linear_average_and_pairing(self):
        def packet(i, amp):
            k = np.arange(-26, 27)
            h = amp * np.exp(-2j * np.pi * i * k / 64)
            qi = np.rint(np.stack([h.imag, h.real], axis=1)).astype("i1")
            return Frame(i, i * 5000, 0, 0, -30, False, qi.tobytes())

        a, b, c = packet(0, 80), packet(1, 20), packet(2, 100)

        def rx(frames):
            return SimpleNamespace(
                rows=frames, reference=a, name="rx", last=0, count=3, bad=0
            )

        for axis in ["time", "packet"]:
            meta, data = render(
                [rx([a, b, c]), rx([a, b])], {"mode": ["pdp"], "axis": [axis]}, 53
            )
            self.assertEqual(data, b"")
            r = meta["receivers"][0]
            self.assertEqual((r["count"], r["span"]), (2, 5))
            self.assertEqual(r["db"], meta["receivers"][1]["db"])
            z = np.frombuffer(a.tones + b.tones, np.int8).reshape(2, 53, 2)
            h = z[:, :, 1] + 1j * z[:, :, 0]
            h[:, 26] = 0
            p = np.mean(abs(cir_response(h)) ** 2, axis=0)
            np.testing.assert_allclose(r["db"], 10 * np.log10(p / p.max()), atol=0.001)

    def test_timing(self):
        for width, n in [(53, 64), (57, 64), (117, 128), (245, 256)]:
            for shift in [-3, 0, 5]:
                k = np.arange(width) - width // 2
                h = np.exp(-2j * np.pi * shift * k / n)
                self.assertEqual(abs(cir_response(h[None])[0]).argmax(), n // 2 + shift)
                qi = np.rint(60 * np.stack([h.imag, h.real], axis=1)).astype("i1")
                f = Frame(1, 1000, 0, 0, -30, False, qi.tobytes())
                rx = SimpleNamespace(
                    rows=[f], reference=f, name="A", last=0, count=1, bad=0
                )
                meta, data = render([rx], {"mode": ["cir"], "slope": ["1"]}, width)
                img = np.frombuffer(data, "u1").reshape(2, 200, n)
                self.assertEqual(meta["delayNs"], 25 if n == 128 else 50)
                self.assertEqual(img[0, 0].argmax(), n // 2 + shift)
                self.assertTrue((img[:, 1:] == 255).all())
