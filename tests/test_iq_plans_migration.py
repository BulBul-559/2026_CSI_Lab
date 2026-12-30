"""T03. Recoverable v17 migration, on synthetic data only."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from csi_lab import store
from csi_lab.store import Store, digest


def old_db(root):
    scripts = Path(store.__file__).with_name("migrations")
    with closing(sqlite3.connect(root / "lab.sqlite")) as cx, cx:
        for number, path in enumerate(sorted(scripts.glob("*.sql"))[:17], 1):
            text = path.read_text(encoding="utf8")
            cx.executescript(text)
            cx.execute(
                "INSERT INTO schema_migration VALUES(?,?,1)", (number, digest(text))
            )
        cx.executescript("""
            PRAGMA user_version=17;
            INSERT INTO project VALUES('p','空教室','','','','',0,1,1,1);
            INSERT INTO scene_version VALUES('s','p',1,NULL,'教四','{}',NULL,'{}',1);
            INSERT INTO job VALUES('j','s','existing','{}',3,1,2,0,1);
            INSERT INTO location VALUES('l','s','U001',1,2,1,'地面',NULL,'',1,NULL,1);
            INSERT INTO tx_site VALUES('b','s','B001',1,1,1,'地面',NULL,'',1,NULL,1);
            INSERT INTO device(device_id,firmware_id,model,label,created_at) VALUES
                ('a',0,'C5','Board A',1), ('b',1,'C5','Board B',1);
            INSERT INTO task VALUES('t','j','b','a',11,4,2462000000,'{"direction":"BOTH"}',
                '{}','{}','{}','0.0.0','v',2,1,2,'双向任务');
            INSERT INTO plan_version VALUES('v','t',1,'published',NULL,'initial','{}','h',1);
            INSERT INTO task_rx VALUES('t','R','b','target','moving','usb');
            INSERT INTO station VALUES('st','t',NULL,1,1,1,1);
            INSERT INTO plan_station VALUES('v','st',1,1,'');
            INSERT INTO station_rx VALUES('v','st','R','l',NULL,'');
        """)
        assert not cx.execute("PRAGMA foreign_key_check").fetchall()
        return cx.execute("SELECT * FROM task").fetchone()


def test_upgrade_retains_ids_and_kind_constraints(tmp_path):
    original = old_db(tmp_path)
    db = Store(tmp_path)
    db.start()
    try:
        with db.transaction(True) as cx:
            assert cx.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert not cx.execute("PRAGMA foreign_key_check").fetchall()
            assert tuple(
                cx.execute("SELECT * FROM visible_task").fetchone()
            ) == original + ("csi",)
            assert cx.execute("SELECT kind FROM visible_job").fetchone()[0] == "csi"
            assert (
                cx.execute(
                    "SELECT count(*) FROM station_rx JOIN plan_station USING(plan_version_id,station_id) JOIN plan_version USING(plan_version_id) JOIN task USING(task_id)"
                ).fetchone()[0]
                == 1
            )
            for change in (
                "tx_device_id=NULL",
                "channel=NULL",
                "tx_site_id=NULL",
                "mode_id=NULL",
                "kind='iq'",
                "kind='iq',tx_site_id=NULL,tx_device_id=NULL,channel=NULL,mode_id=NULL",
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    cx.execute("UPDATE task SET " + change)
            with pytest.raises(sqlite3.IntegrityError):
                cx.execute("UPDATE job SET kind='iq'")
    finally:
        db.close()


def test_interrupted_task_swap_rolls_back_then_reopens(tmp_path, monkeypatch):
    original = old_db(tmp_path)
    db = Store(tmp_path)
    connect = db._connect

    def interrupted():
        cx = connect()

        def authorize(code, table, *_):
            if code == sqlite3.SQLITE_DROP_TABLE and table == "task":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        cx.set_authorizer(authorize)
        return cx

    with monkeypatch.context() as context:
        context.setattr(db, "_connect", interrupted)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            db.start()
    with closing(sqlite3.connect(tmp_path / "lab.sqlite")) as cx:
        assert cx.execute("PRAGMA user_version").fetchone()[0] == 17
        assert cx.execute("SELECT * FROM visible_task").fetchone() == original
        assert not cx.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='task_new'"
        ).fetchone()
        assert not cx.execute("PRAGMA foreign_key_check").fetchall()
    db.start()
    db.close()
