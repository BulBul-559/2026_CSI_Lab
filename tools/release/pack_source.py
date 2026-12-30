"""Audit the committed CSI Lab tree and export an offline build input, not a release."""

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.release.pack_agent import SOURCES, constant

ROOT = Path(__file__).resolve().parents[2]
# Review new directories, binary assets and configuration formats explicitly.
FIXED = {
    ".gitattributes",
    ".gitignore",
    "CMakeLists.txt",
    "main/CMakeLists.txt",
    "main/board_info.h",
    "firmware/dual/lab_mode.h",
    "firmware/dual/lab_mode.c",
    "firmware/dual/partitions.csv",
    "firmware/dual/iq_tx_wire.h",
    "firmware/dual/iq_rx_bench.h",
    "firmware/dual/iq_rx_s31.h",
    "firmware/dual/iq_air_window.c",
    "firmware/dual/iq_air_window.h",
    "firmware/dual/iq_remote.c",
    "firmware/dual/iq_remote.h",
    "firmware/dual/iq_retained.h",
    "firmware/dual/iq_retained_radio.c",
    "firmware/dual/iq_retained_radio.h",
    "firmware/dual/s31_core_reset.h",
    "firmware/dual/s31_reset_uart.c",
    "firmware/dual/mode_bench.c",
    "firmware/dual/mode_bench.h",
    "firmware/iq_blocks/s31_blocks.inc",
    "firmware/iq_blocks/s31_block_plan.h",
    "firmware/iq_stream/s31_pump.inc",
    "firmware/iq_stream/s31_stream.c",
    "firmware/iq_stream/s31_stream.h",
    "firmware/dual/iq_tx.c",
    "firmware/dual/iq_tx.h",
    "main/cache_range.h",
    "main/control.h",
    "main/die_temp.h",
    "main/ether.h",
    "main/frame_cache.h",
    "main/readout.h",
    "main/modes.c",
    "main/tx.c",
    "main/rx.c",
    "sdkconfig.defaults",
    "sdkconfig.defaults.esp32c5",
    "sdkconfig.defaults.esp32s31",
    "requirements.txt",
    "requirements-hub.txt",
    "requirements-dev.txt",
    "pytest.ini",
    "tools/acceptance/matlab/iq_lab_he_decode.m",
    "tools/acceptance/iq_pair_view.html",
    "tools/acceptance/iq_frame_view.html",
    "he20_com13.csv",
    "he20_c5_pair.csv",
    "Start-Hub.ps1",
    "Start-Lab.ps1",
    "Start-CSI-Lab.cmd",
    "AgentBundle.py",
    "tests/agent_deployment.ps1",
    "Start-Node.ps1",
    "Update-MiniHostAgent.ps1",
    "Set-MiniHostHub.ps1",
    "Rollback-MiniHostAgent.ps1",
    "index.html",
    "multi.html",
    "station.html",
    "web/index.html",
    "web/package.json",
    "web/package-lock.json",
    "web/tsconfig.json",
    "web/vite.config.ts",
    "web/playwright.config.mjs",
    "docs/v1.0.0/prototype/index.html",
    "docs/v1.0.0/prototype/ui.css",
    "docs/v1.0.0/prototype/coverage-preview.png",
    "docs/v1.0.0/prototype/desktop-preview.png",
    "docs/v1.0.0/prototype/field-preview.png",
}
TYPES = {
    "": {"py", "md"},
    "csi_lab": {"py"},
    "csi_lab/hardware": {"py"},
    "csi_lab/signal": {"py"},
    "tools": {"py"},
    "tools/acceptance": {"py"},
    "tools/release": {"py"},
    "experiments": {"py"},
    "experiments/legacy": {"py"},
    "experiments/analysis": {"py"},
    "experiments/measurements": {"py"},
    "csi_lab/migrations": {"sql"},
    "docs": {"md"},
    "docs/operations": {"md"},
    "docs/design": {"md"},
    "docs/research": {"md"},
    "docs/archive": {"md"},
    "docs/v1.0.0": {"md"},
    "docs/v1.0.0/prototype": {"js"},
    "web/src": {"ts", "css", "vue"},
    "web/tests": {"py", "mjs"},
    "tests": {"py"},
    "tests/legacy": {"py"},
}
REQUIRED = (
    FIXED
    | set(SOURCES)
    | {
        "README.md",
        "csi_lab/__main__.py",
        "csi_lab/app.py",
        "csi_lab/lan.py",
        "tests/pack_release.py",
        "control_keys.py",
        "csi_lab/resources.py",
        "csi_lab/signal/__init__.py",
        "csi_lab/signal/spectrum.py",
        "csi_lab/signal/stability.py",
        "csi_lab/signal/processing.py",
        "csi_lab/signal/waveform.py",
        "tools/__init__.py",
        "tools/release/__init__.py",
        "tools/release/pack_agent.py",
        "tools/release/pack_release.py",
        "tools/release/pack_source.py",
        "web/src/App.vue",
        "web/src/main.ts",
        "tests/pack_agent.py",
        "tests/pack_source.py",
    }
)


def check(ok, message):
    if not ok:
        raise ValueError(message)


def allowed(path):
    if path in FIXED:
        return True
    directory, _, filename = path.rpartition("/")
    stem, _, ext = filename.rpartition(".")
    return bool(
        ext in TYPES.get(directory, ())
        and re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", stem)
        and not re.search(
            r"(?i)(?:credentials?|private[_-]?key|secrets?|passwords?)", stem
        )
    )


def paths(tree):
    names = set()
    seen = set()
    for record in tree.rstrip(b"\0").split(b"\0"):
        head, name = record.decode().split("\t", 1)
        mode, kind, _ = head.split()
        check(
            mode in ("100644", "100755") and kind == "blob" and allowed(name),
            f"不在源码范围内或为链接，请核对 {name}",
        )
        check(name.casefold() not in seen, f"Windows 文件名冲突 {name}")
        seen.add(name.casefold())
        names.add(name)
    return names


def versions(z):
    app = constant(z.read("csi_lab/__init__.py"), "__version__")
    web = json.loads(z.read("web/package.json"))
    lock = json.loads(z.read("web/package-lock.json"))
    check(
        app == web["version"] == lock["version"] == lock["packages"][""]["version"],
        "Hub、Agent、网页或锁文件版本不一致",
    )
    cap = z.read("csi_lab/capacity.py")
    firmware = constant(cap, "RANGE_FIRMWARE")
    dual = constant(cap, "DUAL_CSI_FIRMWARE")
    protocol = constant(cap, "RANGE_PROTOCOL")
    header = z.read("main/board_info.h").decode()
    readout = z.read("main/readout.h").decode()
    declarations = re.search(
        r'#ifdef\s+LAB_CSI_IMAGE\s+"@CAP 1 [^"\n]+ ([0-9.]+) "\s+'
        r'#else\s+"@CAP 1 [^"\n]+ ([0-9.]+) "\s+#endif\b',
        header,
    )
    check(
        declarations
        and declarations.groups() == (dual, firmware)
        and dual != firmware
        and protocol == 3
        and "%llu %d %u %d 4 %d %x %s %d" in header
        and re.search(r"\.version\s*=\s*3\s*,", readout),
        "固件声明、能力位图或 RANGE 版本不匹配",
    )
    migrations = sorted(
        n
        for n in z.namelist()
        if n.startswith("csi_lab/migrations/") and n.endswith(".sql")
    )
    check(
        migrations
        and all(
            name.startswith(f"csi_lab/migrations/{i:03d}_")
            for i, name in enumerate(migrations, 1)
        ),
        "迁移脚本序号不连续",
    )
    return {
        "app": app,
        "schema": len(migrations),
        "firmware": firmware,
        "dual_csi_firmware": dual,
        "range": protocol,
    }


def git(*args):
    return subprocess.check_output(
        ["git", "-c", "core.autocrlf=false", *args], cwd=ROOT
    )


def pack(dest):
    check(dest.suffix.lower() == ".zip", "请使用新的 .zip 文件")
    check(
        Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() == ROOT,
        "请从 CSI Lab 独立仓库运行",
    )
    commit = git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    names = paths(git("ls-tree", "-rz", commit))
    missing = REQUIRED - names
    check(not missing, "缺少必需文件 " + ", ".join(sorted(missing)))
    # Pin both operations to the same commit. Never walk a live data directory.
    data = git("archive", "--format=zip", commit)
    with ZipFile(io.BytesIO(data)) as z:
        files = [entry.filename for entry in z.infolist() if not entry.is_dir()]
        check(
            set(files) == names and len(files) == len(names) and z.testzip() is None,
            "导出内容与核对的提交不符",
        )
        report = versions(z)
    with dest.open("xb") as out:
        out.write(data)
    return {
        **report,
        "commit": commit,
        "files": len(files),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    try:
        print(json.dumps(pack(parser.parse_args().output), ensure_ascii=False))
    except (OSError, ValueError, subprocess.CalledProcessError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
