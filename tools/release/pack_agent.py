"""Build a source-only Agent ZIP offline with an explicit file allowlist."""

import argparse
import ast
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
SOURCES = (
    "csi_lab/hardware/__init__.py",
    "csi_lab/hardware/port_guard.py",
    "csi_lab/hardware/iq_mode.py",
    "csi_lab/hardware/protocol.py",
    "csi_lab/hardware/serial_io.py",
    "csi_lab/hardware/transport.py",
    "csi_lab/__init__.py",
    "csi_lab/agent.py",
    "csi_lab/discovery.py",
    "csi_lab/board.py",
    "csi_lab/board_info.py",
    "csi_lab/capacity.py",
    "csi_lab/frames.py",
    "csi_lab/presence.py",
    "csi_lab/readout.py",
    "csi_lab/trial.py",
)


def constant(source, name):
    """Read a module constant without importing the driver or probing ports."""
    for statement in ast.parse(source).body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in statement.targets
        ):
            return ast.literal_eval(statement.value)
    raise ValueError(f"缺少版本声明 {name}，请更新 Agent 源码")


def pack_agent(output: Path):
    if output.suffix.lower() != ".zip":
        raise ValueError("输出文件名必须以 .zip 结尾")
    files = {}
    for name in SOURCES:
        source = ROOT / name
        if source.resolve(strict=True) != source:
            raise ValueError(f"源码路径含链接，已停止打包 {name}")
        # Match Git's LF blobs even when a Windows checkout converts to CRLF.
        files[name] = source.read_bytes().replace(b"\r\n", b"\n")

    # Read version declarations from exactly the bytes being shipped.
    version = constant(files["csi_lab/__init__.py"], "__version__")
    protocol = constant(files["csi_lab/capacity.py"], "RANGE_PROTOCOL")
    if protocol != 3:
        raise ValueError("请使用支持 RANGE v3 的 Agent 源码")
    manifest = {
        "version": version,
        "readout": f"RANGE v{protocol}",
        "sha256": {
            name: hashlib.sha256(data).hexdigest() for name, data in files.items()
        },
    }
    files["manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            # Fixed timestamps make two builds from the same sources comparable.
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    contents = buffer.getvalue()
    with output.open("xb") as dest:
        dest.write(contents)
    return version, hashlib.sha256(contents).hexdigest()


def main():
    parser = argparse.ArgumentParser(description="离线打包采集节点源码与 SHA-256 清单")
    parser.add_argument(
        "--output", required=True, type=Path, help="新建的 ZIP 文件路径"
    )
    args = parser.parse_args()
    try:
        version, checksum = pack_agent(args.output)
    except FileExistsError:
        parser.error(f"目标已存在，拒绝覆盖 {args.output}")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Agent {version}  RANGE v3  {args.output}")
    print(f"SHA-256  {checksum}")


if __name__ == "__main__":
    main()
