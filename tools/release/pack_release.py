"""Produce a fresh PC-A distribution and a matching Agent from one Git commit."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.release.pack_source import check, pack


def build(folder, offline=False):
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(dir=folder) as tmp:
        tree = Path(tmp)
        source = tree / "source.zip"
        report = pack(source)
        version = report["app"]
        root = tree / "source"
        with ZipFile(source) as z:
            z.extractall(root)
        source.rename(folder / f"CSI-Lab-source-{version}.zip")
        agent = folder / f"MiniHost-Agent-{version}.zip"
        subprocess.run(
            [sys.executable, "tools/release/pack_agent.py", "--output", str(agent)],
            cwd=root,
            check=True,
        )
        with ZipFile(agent) as z:
            manifest = json.loads(z.read("manifest.json"))
            check(manifest["version"] == version, "Agent 版本不符")
            for name, sha in manifest["sha256"].items():
                data = (root / name).read_bytes().replace(b"\r\n", b"\n")
                check(
                    data == z.read(name) and hashlib.sha256(data).hexdigest() == sha,
                    name,
                )
        web = root / "web"
        npm = shutil.which("npm.cmd") or shutil.which("npm")
        check(npm, "需要安装 npm")
        subprocess.run(
            [
                npm,
                "ci",
                "--no-audit",
                "--no-fund",
                "--offline" if offline else "--prefer-offline",
            ],
            cwd=web,
            check=True,
        )
        # The extracted archive has no .git. Keep the pinned revision even
        # when the staging directory sits inside another checkout.
        subprocess.run(
            [npm, "run", "build"],
            cwd=web,
            check=True,
            env={**os.environ, "CSI_LAB_SOURCE_COMMIT": report["commit"]},
        )
        check((web / "dist/index.html").is_file(), "缺少页面入口")
        hub = folder / f"CSI-Lab-PC-A-{version}.zip"
        with (
            ZipFile(hub, "x", compression=ZIP_DEFLATED) as out,
            ZipFile(folder / f"CSI-Lab-source-{version}.zip") as src,
        ):
            for name in src.namelist():
                if not name.endswith("/"):
                    out.writestr(name, src.read(name))
            for path in sorted((web / "dist").rglob("*")):
                if path.is_file():
                    check(
                        not path.is_symlink()
                        and path.suffix
                        in {".html", ".css", ".js", ".svg", ".woff2", ".png"},
                        str(path),
                    )
                    out.write(path, path.relative_to(root).as_posix())
        with ZipFile(hub) as z:
            check(z.testzip() is None, "PC-A 归档损坏")
        for name in (
            "AgentBundle.py",
            "Update-MiniHostAgent.ps1",
            "Rollback-MiniHostAgent.ps1",
            "Set-MiniHostHub.ps1",
        ):
            shutil.copyfile(root / name, folder / name)
    (folder / "release.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    sums = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
        for p in sorted(folder.iterdir())
    )
    (folder / "SHA256SUMS.txt").write_text(sums, encoding="ascii")
    print(sums)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    build(args.output, args.offline)


if __name__ == "__main__":
    main()
