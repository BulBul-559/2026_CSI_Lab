import pytest
from test_hub import auth, client, headers
from test_plans import checked
from test_publication import start, wait

from csi_lab.app import create_app
from csi_lab.maintenance import backup, restore, verify
from csi_lab.store import uid


def test_recovery(tmp_path):
    root = tmp_path / "source"
    with client(create_app(root, "code")) as c:
        auth(c, "code")
        _, path, _, sha = start(c)
        r = checked(
            c.post(
                path + "/releases",
                json={
                    "validation_hash": sha,
                    "completeness": "partial",
                    "note": "check",
                },
                headers=headers(uid(), 2),
            )
        )
        rid = r["release_id"]
        assert wait(c, rid)["state"] == "ready"
        old = c.cookies.get("lab_session")
        data = c.get("releases/" + rid + "/file").content
        with pytest.raises(RuntimeError):
            backup(root)
    with pytest.raises(ValueError):
        backup(root)
    # A clean restart fences the synthetic session left ready by the test bench.
    with client(create_app(root, "restart")):
        pass
    archive = backup(root)
    dest = tmp_path / "recovered"
    assert verify(archive)["files"]
    restore(archive, dest)
    with client(create_app(dest, "new")) as c:
        c.cookies.set("lab_session", old)
        assert c.get("projects").status_code == 401
        c.cookies.clear()
        auth(c, "new")
        assert c.get("releases/" + rid + "/file").content == data
    with pytest.raises(ValueError):
        restore(archive, root)
    (archive / "exports" / (rid + ".h5")).write_bytes(b"broken")
    with pytest.raises(ValueError):
        restore(archive, tmp_path / "broken")
    assert not (tmp_path / "broken").exists()
