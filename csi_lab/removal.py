"""Transactional hierarchy removal. Never unlink a file before the DB commit."""

import json
import logging
import re

from .http import require
from .store import digest, encode, now, one

# Each list is one SQLite parameter, even for a plan with 10,000 stations.
IDS = "(SELECT value FROM json_each(?))"
ACTIVE = "('settling','arming','recording','draining','finalizing')"


def remaining_scope(cx, original, plans):
    """Restrict a mixed draft to surviving plans and their explicit targets."""
    kept = [i for i in original["plan_version_ids"] if i not in plans]
    if not kept:
        return None
    targets = original["location_ids"]
    if targets:
        available = {
            r[0]
            for r in cx.execute(
                f"SELECT location_id FROM station_rx WHERE plan_version_id IN {IDS} AND role=?",
                (encode(kept), original["target_role"]),
            )
        }
        targets = [i for i in targets if i in available]
        # [] means "all", which would silently broaden a filtered draft.
        if not targets:
            return None
    return {**original, "plan_version_ids": kept, "location_ids": targets}


def find(cx, table, key):
    # Impact and restore always traverse the physical graph, including hidden rows.
    row = one(cx, f"SELECT * FROM {table} WHERE {table}_id=?", key)
    require(row, 404, "NOT_FOUND", "原有记录已不存在")
    return row


class Plan:
    """Recomputed under the Hub write lock. No IDs are accepted from the preview."""

    def __init__(self, cx, kind, key):
        self.kind = kind
        self.key = key
        self.ids = {}
        self.fingerprints = {}
        self.blocked = None
        row = find(cx, kind[:-1], key)
        self.root = row
        parent = kind in ("projects", "jobs", "tasks")
        # Follow the recording hierarchy downward only. An Item request expands
        # to exactly one Package before traversal to preserve the paired event index.
        self.take(cx, "project", [key] if kind == "projects" else [])
        self.take(cx, "scene_version", self.ids["project"], "project")
        self.take(
            cx,
            "job",
            [key] if kind == "jobs" else self.ids["scene_version"],
            None if kind == "jobs" else "scene_version",
        )
        self.take(
            cx,
            "task",
            [key] if kind == "tasks" else self.ids["job"],
            None if kind == "tasks" else "job",
        )
        self.take(cx, "plan_version", self.ids["task"], "task")
        self.take(cx, "station", self.ids["task"], "task")
        if parent:
            self.take(cx, "run", self.ids["station"], "station")
            self.take(cx, "package", self.ids["run"], "run")
        else:
            self.take(cx, "package", [row["package_id"]])
            self.package = find(cx, "package", row["package_id"])
            self.take(cx, "run", [self.package["run_id"]])
            self.station = find(
                cx, "station", find(cx, "run", self.package["run_id"])["station_id"]
            )
        self.take(cx, "item", self.ids["package"], "package")
        self.take(cx, "quality", self.ids["item"], "item")
        for name in ("location", "tx_site"):
            owner = "scene_version" if kind == "projects" else "job"
            self.take(cx, name, self.ids[owner], owner)
        # Sessions and node command numbers are protocol cursors. Preserve them
        # even when a task is gone, but never detach an active session.
        tasks = self.ids["task"] if parent else [self.station["task_id"]]
        if parent and one(
            cx,
            f"SELECT 1 FROM iq_run JOIN station USING(station_id) WHERE task_id IN {IDS}",
            encode(tasks),
        ):
            self.blocked = "包含 IQ 实验记录，请保留原计划和原始数据"
        queues = list(
            cx.execute(
                f"""SELECT DISTINCT q.queue_id,q.version,q.owner,
            EXISTS(SELECT 1 FROM queue_line x WHERE x.queue_id=q.queue_id AND x.state='review') pending
            FROM queue q JOIN queue_line l USING(queue_id)
            WHERE l.task_id IN {IDS} OR l.station_id IN {IDS} OR q.job_id IN {IDS}
            ORDER BY q.queue_id""",
                (
                    encode(self.ids["task"]),
                    encode([] if parent else [self.station["station_id"]]),
                    encode(self.ids["job"]),
                ),
            )
        )
        self.ids["queue"] = [q["queue_id"] for q in queues]
        self.fingerprints["queue"] = [(q["queue_id"], q["version"]) for q in queues]
        if any(q["owner"] or q["pending"] for q in queues):
            self.blocked = "联合队列正在执行或待审核，请先结束并审核队列"
        if one(
            cx,
            f"""SELECT 1 FROM session WHERE task_id IN {IDS} AND state IN ('ready','configuring','stopping')
                   UNION ALL SELECT 1 FROM run JOIN station USING(station_id)
                   WHERE task_id IN {IDS} AND state IN {ACTIVE}""",
            encode(tasks),
            encode(tasks),
        ):
            self.blocked = "有关联会话或采集正在进行，请先结束会话"
        self.datasets(cx)
        self.summary = {
            "kind": kind,
            "id": key,
            "counts": {
                **{
                    t + "s": len(self.ids[t])
                    for t in (
                        "project",
                        "job",
                        "task",
                        "station",
                        "package",
                        "item",
                        "dataset",
                        "release",
                        "queue",
                        "plan_version",
                    )
                },
                "updated_datasets": len(self.updated),
                "rx_points": len(self.ids["location"]),
                "tx_points": len(self.ids["tx_site"]),
            },
            "blocked": self.blocked,
        }
        self.signature = [self.summary, self.fingerprints, self.updated]

    def take(self, cx, name, keys, owner=None):
        field = (owner or name) + "_id"
        # Include versions and point contents, not just counts: replacing an
        # object while a confirmation dialog is open also invalidates the token.
        value = "*" if name in ("location", "tx_site") else name + "_id"
        if name in ("project", "job", "task", "station", "run", "package", "item"):
            value += ",version"
        result = (
            [
                tuple(r)
                for r in cx.execute(
                    f"SELECT {value} FROM {name} WHERE {field} IN {IDS} ORDER BY {name}_id",
                    (encode(keys),),
                )
            ]
            if keys
            else []
        )
        self.ids[name] = [r[0] for r in result]
        self.fingerprints[name] = digest(encode(result))

    def datasets(self, cx):
        plans = set(self.ids["plan_version"])
        packages = set(self.ids["package"])
        self.updated = {}
        self.ids["dataset"] = []
        self.ids["release"] = []
        self.fingerprints["datasets"] = []
        self.fingerprints["releases"] = []
        if not (self.ids["scene_version"] or plans or packages):
            return
        if self.kind == "projects":
            scenes = self.ids["scene_version"]
        elif self.kind == "jobs":
            scenes = [self.root["scene_version_id"]]
        else:
            task = (
                self.root
                if self.kind == "tasks"
                else find(cx, "task", self.station["task_id"])
            )
            scenes = [find(cx, "job", task["job_id"])["scene_version_id"]]
        affected = {
            r[0]
            for r in cx.execute(
                f"SELECT dataset_id FROM selection WHERE package_id IN {IDS}",
                (encode(self.ids["package"]),),
            )
        }
        for d in cx.execute(
            f"SELECT * FROM dataset WHERE scene_version_id IN {IDS} ORDER BY dataset_id",
            (encode(scenes),),
        ):
            did = d["dataset_id"]
            spec = json.loads(d["spec"])
            # A draft may have changed scope since its last frozen publication.
            # Inspect the actual snapshots instead of deleting all its releases.
            fallback = None
            for r in cx.execute(
                """SELECT r.release_id,r.snapshot,w.state FROM release r JOIN work w USING(work_id)
                                       WHERE dataset_id=? ORDER BY revision_no""",
                (did,),
            ):
                snap = json.loads(r["snapshot"])
                if (
                    self.kind == "projects"
                    or plans.intersection(snap["spec"]["plan_version_ids"])
                    or any(
                        cell["package_id"] in packages
                        for g in snap["groups"].values()
                        for cell in g["cells"]
                    )
                ):
                    if r["state"] in ("queued", "running"):
                        self.blocked = "关联数据集正在发布，请等待发布完成或先取消发布"
                    elif r["state"] == "ready":
                        self.blocked = f"已发布数据集 {d['name']} / {r['release_id']} 依赖此记录，请保留原始数据"
                    self.ids["release"].append(r["release_id"])
                    self.fingerprints["releases"].append((r["release_id"], r["state"]))
                else:
                    fallback = snap["spec"]
            if self.kind == "projects":
                self.ids["dataset"].append(did)
            elif plans.intersection(spec["plan_version_ids"]):
                narrowed = remaining_scope(cx, spec, plans)
                if narrowed:
                    self.updated[did] = narrowed
                elif fallback:
                    # Keep an unaffected release accessible under its original dataset.
                    self.updated[did] = {**fallback, "name": d["name"]}
                else:
                    self.ids["dataset"].append(did)
            elif did in affected:
                self.updated[did] = spec
            else:
                continue
            self.fingerprints["datasets"].append((did, d["version"]))

    def execute(self, cx):
        require(not self.blocked, 409, "IN_USE", self.blocked)
        sets = {k: encode(v) for k, v in self.ids.items()}

        def drop(table, owner=None):
            owner = owner or table
            if self.ids[owner]:
                cx.execute(
                    f"DELETE FROM {table} WHERE {owner}_id IN {IDS}", (sets[owner],)
                )

        work = [
            r[0]
            for r in cx.execute(
                f"""SELECT work_id FROM release WHERE release_id IN {IDS}
                UNION SELECT work_id FROM quality_work WHERE quality_id IN {IDS}""",
                (sets["release"], sets["quality"]),
            )
        ]
        cx.execute(
            f"""INSERT OR IGNORE INTO file_cleanup
            SELECT 'exports/' || release_id || '.h5' FROM release WHERE release_id IN {IDS}""",
            (sets["release"],),
        )
        drop("queue")
        drop("release")
        drop("selection", "dataset")
        drop("selection", "package")
        drop("dataset")
        for key, spec in self.updated.items():
            cx.execute(
                """UPDATE dataset SET version=version+1,spec=?,updated_at=? WHERE dataset_id=?""",
                (encode(spec), now(), key),
            )
        drop("review_quality", "quality")
        for table in ("review", "annotation", "receipt"):
            drop(table, "package")
        drop("quality_work", "quality")
        cx.execute(
            f"DELETE FROM work WHERE work_id IN {IDS} AND NOT EXISTS(SELECT 1 FROM quality_work q WHERE q.work_id=work.work_id)",
            (encode(work),),
        )
        drop("quality")
        drop("chunk", "item")
        drop("item_end", "item")
        drop("item")

        if self.kind in ("items", "packages"):
            # Re-link later attempts, including cancelled ones with no package.
            for table in ("package", "run"):
                cx.execute(
                    f"""UPDATE {table} SET previous_package_id=?,version=version+1
                           WHERE previous_package_id=?""",
                    (self.package["previous_package_id"], self.package["package_id"]),
                )
        elif self.ids["run"]:
            # A repeated capture forms a cycle between run.previous_package_id
            # and package.run_id. Only clear links within the removed subtree.
            cx.execute(
                f"UPDATE run SET previous_package_id=NULL WHERE run_id IN {IDS}",
                (sets["run"],),
            )
        drop("package")
        cx.execute(
            f"""UPDATE node_command SET run_id=NULL,
              payload=json_remove(payload,'$.assigned_items','$.package_id')
              WHERE run_id IN {IDS}""",
            (sets["run"],),
        )
        drop("run")
        if self.kind in ("items", "packages"):
            cx.execute(
                """UPDATE station SET version=version+1,updated_at=?,
                first_triggered_at=(SELECT min(triggered_at) FROM package JOIN run USING(run_id)
                  WHERE run.station_id=station.station_id) WHERE station_id=?""",
                (now(), self.station["station_id"]),
            )

        cx.execute(
            f"UPDATE session SET task_id=NULL WHERE task_id IN {IDS}", (sets["task"],)
        )
        cx.execute(
            f"UPDATE task SET active_plan_version_id=NULL WHERE task_id IN {IDS}",
            (sets["task"],),
        )
        drop("station_rx", "plan_version")
        drop("plan_station", "plan_version")
        drop("station")
        drop("plan_version")
        drop("task_rx", "task")
        drop("task")
        if self.kind == "tasks":
            cx.execute(
                "UPDATE job SET version=version+1,updated_at=? WHERE job_id=?",
                (now(), self.root["job_id"]),
            )
        for table in ("location", "tx_site", "job", "scene_version", "project"):
            drop(table)

        # A block can be shared even by a different project. Only the last
        # owner may remove an object, and only after commit in cleanup().
        assets = set()
        for owner in ("project", "scene_version", "package", "item"):
            if self.ids[owner]:
                assets.update(
                    r[0]
                    for r in cx.execute(
                        f"DELETE FROM asset_usage WHERE owner_type=? AND owner_id IN {IDS} RETURNING asset_id",
                        (owner, sets[owner]),
                    )
                )
        orphaned = cx.execute(
            f"""DELETE FROM asset WHERE asset_id IN {IDS}
              AND NOT EXISTS(SELECT 1 FROM asset_usage u WHERE u.asset_id=asset.asset_id)
              RETURNING relative_path""",
            (encode(sorted(assets)),),
        ).fetchall()
        cx.executemany("INSERT OR IGNORE INTO file_cleanup VALUES(?)", orphaned)


def cleanup(store, library=None):
    """Retry interrupted or locked files on startup and after each deletion."""
    log = logging.getLogger(__name__)
    cursor = ""
    while True:
        with store.transaction(True) as cx:
            # An incoming recording may already have installed a duplicate
            # CSB1 file outside the writer lock, just before its registration.
            if one(cx, f"SELECT 1 FROM run WHERE state IN {ACTIVE}"):
                return
            batch = cx.execute(
                "SELECT relative_path FROM file_cleanup WHERE relative_path>? ORDER BY relative_path LIMIT 128",
                (cursor,),
            ).fetchall()
            if not batch:
                return
            for (cursor,) in batch:
                path = store.root / cursor
                export = re.fullmatch(r"exports/([a-f0-9-]{36})\.h5", cursor)
                try:
                    if (
                        not (
                            export
                            or re.fullmatch(r"objects/[a-f0-9]{2}/[a-f0-9]{64}", cursor)
                        )
                        or path.resolve() != path
                    ):
                        log.error("Invalid pending deletion path %r", cursor)
                        continue
                    if export:
                        referenced = one(
                            cx, "SELECT 1 FROM release WHERE release_id=?", export[1]
                        )
                    else:
                        referenced = one(
                            cx, "SELECT 1 FROM asset WHERE relative_path=?", cursor
                        )
                    if not referenced:
                        if export and library:
                            library.invalidate(path)
                        path.unlink(missing_ok=True)
                except OSError:
                    log.warning("File deletion pending %r", cursor, exc_info=True)
                    continue
                cx.execute("DELETE FROM file_cleanup WHERE relative_path=?", (cursor,))
        if len(batch) < 128:
            return
