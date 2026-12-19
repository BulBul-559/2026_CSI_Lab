"""Immutable object installation and independent ownership references."""

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .store import now, one, uid


@dataclass(frozen=True)
class Object:
    sha256: str
    size: int
    relative_path: str
    media_type: str


def install(store, content, media_type):
    sha = hashlib.sha256(content).hexdigest()
    relative = "objects/" + sha[:2] + "/" + sha
    path = store.root / relative
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(
            dir=store.root / "staging", delete=False
        ) as out:
            tmp = Path(out.name)
            try:
                out.write(content)
                out.flush()
                os.fsync(out.fileno())
            except BaseException:
                out.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            # Windows rename refuses to overwrite, including on non-NTFS disks.
            if os.name == "nt":
                os.rename(tmp, path)
            else:
                os.link(tmp, path)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    if path.read_bytes() != content:
        raise ValueError("已有对象内容损坏")
    return Object(sha, len(content), relative, media_type)


def register(cx, obj, owner_type, owner_id, purpose, name=""):
    cx.execute(
        """INSERT INTO asset VALUES (?,?,?,?,?,?) ON CONFLICT(sha256) DO NOTHING""",
        (uid(), obj.sha256, obj.size, obj.relative_path, obj.media_type, now()),
    )
    row = one(cx, "SELECT * FROM asset WHERE sha256=?", obj.sha256)
    if row["size_bytes"] != obj.size or row["relative_path"] != obj.relative_path:
        raise ValueError("对象元信息不一致")
    key = row["asset_id"]
    cx.execute(
        "INSERT INTO asset_usage VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
        (key, owner_type, owner_id, purpose, name),
    )
    return key


def load(store, asset):
    path = (store.root / asset["relative_path"]).resolve()
    if not path.is_relative_to(store.root / "objects"):
        raise ValueError("非法存储路径")
    data = path.read_bytes()
    if (
        len(data) != asset["size_bytes"]
        or hashlib.sha256(data).hexdigest() != asset["sha256"]
    ):
        raise ValueError("对象摘要校验失败")
    return data
