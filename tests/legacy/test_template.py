import json
import unittest
from types import SimpleNamespace

import numpy as np

from experiments.legacy.multi_view import TEMPLATE, LabFrame, Monitor
from experiments.legacy.viewer import cfr, cir_response, planes, power_delay_profile


class TemplateTest(unittest.TestCase):
    def setUp(self):
        h = 60 * np.conj(TEMPLATE)
        q = np.rint(np.c_[h.imag, h.real]).astype("i1")
        self.f = LabFrame(1, 15000, 0, 0, -35, False, q.tobytes(), -90)
        self.v = np.abs(np.arange(-122, 123)) > 1

    def test_independent(self):
        for align in [True, False]:
            for slope in [True, False]:

                def run(iq, factor, align=align, slope=slope):
                    return np.array(
                        planes(
                            [self.f],
                            self.f,
                            15000,
                            align,
                            slope,
                            iq,
                            245,
                            True,
                            factor=factor,
                        )
                    )[:, 0]

                a, b = run(False, None), run(False, TEMPLATE)
                np.testing.assert_equal(a[0], b[0])
                self.assertTrue(np.isnan(b[:, ~self.v]).all())
                np.testing.assert_allclose(
                    b[1, self.v] - a[1, self.v],
                    np.angle(TEMPLATE[self.v], deg=True),
                    atol=0.0001,
                )

                def z(factor):
                    i, q = run(True, factor)
                    return i + 1j * q

                np.testing.assert_allclose(z(TEMPLATE), z(None) * TEMPLATE, atol=0.0001)

    def test_delay(self):
        y = cir_response(cfr([self.f]) * TEMPLATE)
        db = 20 * np.log10(np.maximum(abs(y) / abs(y).max(), 1e-6))
        np.testing.assert_allclose(
            power_delay_profile([self.f], TEMPLATE)["db"], db[0], atol=0.001
        )
        a, _b = planes(
            [self.f], self.f, 15000, False, False, False, 256, cir=True, factor=TEMPLATE
        )
        np.testing.assert_allclose(a[0], np.maximum(db[0], -60), atol=0.001)

    def test_gate(self):
        mon = Monitor()
        rx = [
            SimpleNamespace(
                rows=[self.f],
                last=0,
                wrong=0,
                count=1,
                name="test",
                bad=0,
                reference=self.f,
                number=i,
                fmt="HE SU",
            )
            for i in [0, 1]
        ]

        def snapshot(q):
            header, pixels = mon.snapshot(q).split(b"\n", 1)
            return json.loads(header), pixels

        for c in (1, 6, 11):
            mon.stream = ((2, c, 4, 0, 10000), rx)
            q = {"limit": ["40"], "spatial": ["1"]}
            a, x = snapshot(q)
            b, y = snapshot(dict(q, template=["1"]))
            self.assertFalse(a["templateOn"])
            self.assertTrue(b["templateOn"])
            self.assertEqual(a["spatial"], b["spatial"])
            self.assertNotEqual(x, y)
            self.assertEqual(snapshot(q)[1], x)
        mon.stream = None
        for settings in [
            (1, 11, 4, 0),
            (2, 11, 4, 1),
            (2, 11, 1, 0),
            (2, 11, 5, 0),
            (0, 157, 4, 0),
        ]:
            mon.settings = (*settings, 10000)
            self.assertFalse(snapshot({"template": ["1"]})[0]["templateOn"])
