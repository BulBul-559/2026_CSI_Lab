from pathlib import Path

import h5py
import numpy as np
import pytest
from fastapi.testclient import TestClient

from csi_lab.views import standalone

SAMPLE = Path("docs/result_000.h5")
URL = "http://127.0.0.1"


def client(app):
    return TestClient(
        app,
        base_url=URL + "/api/v1/",
        client=("127.0.0.1", 1234),
        headers={"Origin": URL},
    )


def fake(path):
    with h5py.File(path, "w") as f:
        f["meta/contract_name"] = "sionna_measurement_sim_hdf5"
        f["meta/schema_version"] = "2.3.0"
        f["frequency/center_frequency_hz"] = 1e9
        f["frequency/subcarrier_spacing_hz"] = 30000
        f["frequency/frequencies_hz"] = 1e9 + np.arange(48) * 30000
        for a, n in (("tx", 10), ("rx", 1)):
            f["topology/" + a + "_positions_m"] = np.zeros((n, 3))
            f["topology/" + a + "_labels"] = [str(i) for i in range(n)]
        f["observation/valid_mask"] = np.ones((1, 10, 1), bool)
        x = (np.arange(48) * 0.0001 + 1j * 0.01).astype("complex64")
        f["observation/cfr_est"] = np.broadcast_to(x, (1, 10, 1, 16, 2, 48))
        f["channel/truth/cfr"] = np.broadcast_to(x * 2, (10, 1, 16, 2, 48))


def test_standalone(tmp_path):
    sample = tmp_path / "file.h5"
    fake(sample)
    if SAMPLE.exists():
        sample = SAMPLE
    app = standalone()
    with client(app) as c, h5py.File(sample) as f:
        upload = c.post("views", files={"file": ("sim.h5", sample.read_bytes())})
        assert upload.status_code == 200, upload.text[:250]
        url = "views/" + upload.json()["view_id"]
        assert client(app).get(url).status_code == 404
        assert c.get("projects").status_code == 404
        assert (
            c.post("views", headers={"Origin": "https://example.com"}).status_code
            == 403
        )
        n = len(f["frequency/frequencies_hz"])
        idx = {"tx": 9, "rx": 0, "rx_ant": 15, "tx_ant": 1}
        for sig in ("estimated", "truth"):
            data = {"group_id": "simulation", "signal": sig, "indices": idx}
            reply = c.post(url + "/slice", json=data).json()
            src = (
                f["observation/cfr_est"][0, 9, 0, 15, 1]
                if sig == "estimated"
                else f["channel/truth/cfr"][9, 0, 15, 1]
            )
            assert len(reply["real"]) == n and reply["valid_mask"] == [True]
            np.testing.assert_array_equal(
                np.array(reply["real"]) + 1j * np.array(reply["imag"]), src
            )
            z = c.post(
                url + "/preview",
                json={
                    **data,
                    "processing": {"normalize": True, "align": True, "slope": True},
                },
            ).json()
            out = np.asarray(z["real"]) + 1j * np.asarray(z["imag"])
            assert abs(np.median(np.log(abs(out)))) < 1e-5
            np.testing.assert_array_equal(z["original"]["i"], src.real)
        assert (
            c.post(
                url + "/slice", json={**data, "indices": {"snapshot": 0}}
            ).status_code
            == 422
        )
        assert (
            c.post(url + "/slice", json={**data, "indices": {"tx": 10}}).status_code
            == 422
        )
        assert c.delete(url).is_success
        assert not list(app.state.library.root.iterdir())
        assert c.get(url).status_code == 404


@pytest.mark.parametrize("bad", ["missing", "link", "soft", "malformed"])
def test_bad_file(tmp_path, bad):
    p = tmp_path / "f.h5"
    fake(p)
    with h5py.File(p, "a") as f:
        if bad == "link":
            f["other"] = h5py.ExternalLink("outside.h5", "/data")
        if bad == "soft":
            f["other"] = h5py.SoftLink("/meta")
        if bad == "missing":
            del f["observation/valid_mask"]
    with client(standalone()) as c:
        r = c.post(
            "views",
            files={"file": ("x", b"bad" if bad == "malformed" else p.read_bytes())},
        )
        assert r.status_code == 422
        assert not list(c.app.state.library.root.iterdir())
