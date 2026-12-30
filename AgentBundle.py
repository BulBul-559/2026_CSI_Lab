"""Offline MiniHost deployment checks. Run with the trusted interpreter and -I -B.

Only standard library code runs before the ZIP digest, manifest and complete
module tree match. Old releases put three transport modules at the root.
"""

import argparse
import hashlib
import io
import json
import re
import stat
import sys
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile

LEGACY = {"modes.py", "radio.py", "transport.py"}
MODULE = re.compile(r"csi_lab/(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*\.py", re.ASCII)
DEVICE = re.compile(r"(?:AUX|CON|NUL|PRN|COM[1-9]|LPT[1-9])", re.IGNORECASE)
REQUIRED = {"manifest.json", "csi_lab/__init__.py", "csi_lab/agent.py"}


def unique_object(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ValueError(f"Duplicate manifest key: {name}")
        obj[name] = value
    return obj


def check_bundle(archive: Path, digest: str):
    contents = archive.read_bytes()
    if hashlib.sha256(contents).hexdigest() != digest.lower():
        raise ValueError("Archive digest mismatch")
    files = {}
    # Include intermediate components in case checks, even on a POSIX test host.
    paths = {}
    with ZipFile(io.BytesIO(contents)) as bundle:
        for entry in bundle.infolist():
            name = entry.filename
            if (
                name != entry.orig_filename
                or name in files
                or (
                    name != "manifest.json"
                    and name not in LEGACY
                    and not MODULE.fullmatch(name)
                )
                or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                or entry.external_attr
                & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY)
            ):
                raise ValueError(f"Unexpected archive entry: {name}")
            path = ""
            for part in name.split("/"):
                path += "/" + part
                if (
                    DEVICE.fullmatch(part.split(".")[0])
                    or paths.setdefault(path.casefold(), path) != path
                ):
                    raise ValueError(f"Invalid Windows path: {name}")
            files[name] = bundle.read(entry)
    if not REQUIRED.issubset(files):
        raise ValueError("Incomplete Agent bundle")
    manifest = json.loads(files["manifest.json"], object_pairs_hook=unique_object)
    hashes = {
        name: hashlib.sha256(data).hexdigest()
        for name, data in files.items()
        if name != "manifest.json"
    }
    if (
        not isinstance(manifest, dict)
        or manifest.get("readout") != "RANGE v3"
        or manifest.get("sha256") != hashes
    ):
        raise ValueError("Invalid manifest or unsupported protocol")
    return files


def plain_directory(path: Path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"Unexpected directory or link: {path}")


def verify_tree(root: Path, files: dict[str, bytes]):
    directories = {parent.as_posix() for name in files for parent in Path(name).parents}
    seen = set()
    pending = [root]
    while pending:
        folder = pending.pop()
        plain_directory(folder)
        for child in folder.iterdir():
            relative = child.relative_to(root)
            name = relative.as_posix()
            info = child.lstat()
            if (
                getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError(f"Unexpected link: {name}")
            if stat.S_ISDIR(info.st_mode) and name in directories:
                pending.append(child)
            elif (
                name in files
                and stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and child.read_bytes() == files[name]
            ):
                seen.add(name)
            else:
                raise ValueError(f"Unexpected or modified release entry: {name}")
    if seen != files.keys():
        raise ValueError(f"Missing release entries: {sorted(files.keys() - seen)}")


def validate(action: str, archive: Path, digest: str, target: Path):
    if target.name != "agent-" + digest[:16].lower():
        raise ValueError("Unexpected release path")
    plain_directory(target.parent)
    files = check_bundle(archive, digest)
    try:
        target.lstat()
    except FileNotFoundError:
        if action == "check":
            return
        if action != "install":
            raise
        # Never merge a new release with an existing directory. Only publish
        # the fully verified staging tree, on the same volume as the runtime.
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            stage = Path(temp) / "release"
            for name, data in files.items():
                dest = stage / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as output:
                    output.write(data)
            verify_tree(stage, files)
            stage.rename(target)
    verify_tree(target, files)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "install", "verify"])
    parser.add_argument("archive", type=Path)
    parser.add_argument("digest")
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        validate(args.action, args.archive, args.digest, args.target)
    except (ValueError, OSError, BadZipFile) as exc:
        sys.exit(f"Agent verification failed: {exc}")
