"""Synthetic v21 IQ recordings, including an interrupted v22 table replacement."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from csi_lab import store


def _old(root):
    migrations = Path(store.__file__).with_name("migrations")
    with closing(sqlite3.connect(root / "lab.sqlite")) as cx, cx:
        for version, path in enumerate(sorted(migrations.glob("*.sql"))[:21], 1):
            sql = path.read_text(encoding="utf-8")
            cx.executescript(sql)
            cx.execute(
                "INSERT INTO schema_migration VALUES(?,?,1)",
                (version, store.digest(sql)),
            )
        cx.executescript("""
            PRAGMA user_version=21;
            PRAGMA foreign_keys=ON;
            INSERT INTO operator VALUES('o','台架',1,1,1,1,1);
            INSERT INTO client VALUES('c','test',1,1,NULL,1);
            INSERT INTO project VALUES('p','模拟','','','','',0,1,1,1);
            INSERT INTO scene_version VALUES('s','p',1,NULL,'测试','{}',NULL,'{}',1);
            INSERT INTO job VALUES('j','s','监听','{}',1,1,1,0,1,'iq');
            INSERT INTO device(device_id,firmware_id,model,label,created_at)
                VALUES('d',0,'C5','test',1);
            INSERT INTO task VALUES('t','j',NULL,NULL,NULL,NULL,2462000000,
                '{}','{}','{}','{}','listen',NULL,1,1,1,'监听','iq');
            INSERT INTO plan_version VALUES('v','t',1,'published',NULL,'发布','{}','hash',1);
            UPDATE task SET active_plan_version_id='v' WHERE task_id='t';
            INSERT INTO station VALUES('st','t',NULL,1,1,1,1);
            INSERT INTO plan_station VALUES('v','st',1,1,'');
            INSERT INTO iq_run VALUES
                ('r','pkg','item','st','v','hash','d','c','o','epoch',2,'{}',
                 'rejected',3,NULL,'{"recovery":"confirmed"}',1,3,9),
                ('r2','pkg2','item2','st','v','hash','d','c','o','epoch',1,'{}',
                 'accepted',2,NULL,'{}',4,6,12);
            INSERT INTO iq_review VALUES('r','o','rejected','一段中断',3),
                                        ('r2','o','accepted','录制完整',6);
            INSERT INTO asset VALUES
                ('a',hex(zeroblob(32)),358912,'objects/a','application/octet-stream',1),
                ('b',hex(zeroblob(31))||'01',91,'objects/b','application/octet-stream',2);
            INSERT INTO iq_segment VALUES
                ('r',1,'s1','a','{"board":"C5"}','{"verified":true}',NULL,1),
                ('r',2,'s2','b','{"bytes":91}','{"verified":false}','PARTIAL',2),
                ('r2',1,'s3','a','{"board":"C5"}','{"verified":true}',NULL,5);
            INSERT INTO asset_usage VALUES('a','iq_segment','s1','raw',''),
                ('b','iq_segment','s2','raw',''),('a','iq_segment','s3','raw','');
        """)
        assert cx.execute("PRAGMA foreign_key_check").fetchall() == []
        return _snapshot(cx)


def _snapshot(cx):
    return {
        name: [tuple(row) for row in cx.execute(f"SELECT * FROM {name} ORDER BY 1,2,3")]
        for name in ("iq_run", "iq_review", "iq_segment", "asset", "asset_usage")
    }


def test_single_lane_upgrade_and_two_lanes_in_one_round(tmp_path):
    old = _old(tmp_path)
    db = store.Store(tmp_path)
    with closing(db):
        db.start()
        with db.transaction(True) as cx:
            assert cx.execute("PRAGMA user_version").fetchone()[0] >= 22
            assert cx.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            expected = {**old, "iq_segment": [row + (1,) for row in old["iq_segment"]]}
            assert _snapshot(cx) == expected
            assert not cx.execute("PRAGMA foreign_key_check").fetchall()
            assert (
                cx.execute("""
                SELECT count(*) FROM iq_segment s JOIN asset_usage u
                    ON s.asset_id=u.asset_id AND s.segment_id=u.owner_id
                JOIN iq_run USING(run_id) JOIN iq_review USING(run_id)
            """).fetchone()[0]
                == 3
            )
            # A legacy INSERT with explicit fields still selects the first lane.
            cx.execute("""
                INSERT INTO iq_run VALUES
                    ('r3','pkg3','item3','st','v','hash','d','c','o','epoch',1,'{}',
                     'recording',1,NULL,'{}',7,7,11)
            """)
            cx.execute("""
                INSERT INTO iq_segment(run_id,round_no,segment_id,asset_id,metadata,quality,created_at)
                    VALUES('r3',1,'s4','a','{}','{}',7)
            """)
            cx.execute(
                "INSERT INTO iq_segment VALUES('r3',1,'s5','b','{}','{}',NULL,7,2)"
            )
            for key, n, sid, asset, lane in (
                ("r3", 1, "collision", "a", 1),
                ("r3", 1, "collision", "b", 2),
                ("r", 4, "s1", "a", 2),
                ("missing", 1, "other", "a", 1),
                ("r", 4, "other", "missing", 1),
                ("r", 0, "other", "a", 1),
                ("r", 4, "other", "a", 0),
                ("r", 4, "other", "a", None),
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    cx.execute(
                        "INSERT INTO iq_segment VALUES(?,?,?,?,'{}','{}',NULL,7,?)",
                        (key, n, sid, asset, lane),
                    )
            final = _snapshot(cx)
            assert [row[-1] for row in final["iq_segment"] if row[0] == "r3"] == [1, 2]
    with closing(store.Store(tmp_path)) as reopened:
        reopened.start()
        with reopened.transaction() as cx:
            assert _snapshot(cx) == final
            assert not cx.execute("PRAGMA foreign_key_check").fetchall()


def test_interrupted_rename_rolls_back_to_v21(tmp_path, monkeypatch):
    old = _old(tmp_path)
    db = store.Store(tmp_path)
    connect = db._connect

    def block_rename():
        cx = connect()

        def authorize(code, _, table, *_args):
            if code == sqlite3.SQLITE_ALTER_TABLE and table == "iq_segment_lanes":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        cx.set_authorizer(authorize)
        return cx

    with monkeypatch.context() as patch:
        patch.setattr(db, "_connect", block_rename)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            db.start()
    with closing(sqlite3.connect(tmp_path / "lab.sqlite")) as cx:
        assert cx.execute("PRAGMA user_version").fetchone()[0] == 21
        assert not cx.execute(
            "SELECT 1 FROM schema_migration WHERE version=22"
        ).fetchone()
        assert not cx.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='iq_segment_lanes'"
        ).fetchone()
        assert _snapshot(cx) == old
        assert not cx.execute("PRAGMA foreign_key_check").fetchall()
    with closing(db):
        db.start()
        with db.transaction() as cx:
            assert _snapshot(cx)["iq_segment"] == [
                row + (1,) for row in old["iq_segment"]
            ]
