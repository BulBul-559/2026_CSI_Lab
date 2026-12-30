"""IQ-100 offline, source-only rebuild of the historical IQ8 experiments.

From CSI_Lab run python -m tools.acceptance.iq_build seal. Copy only
output/iq-build/sources.zip and this script to rebuild elsewhere:
    python iq_build.py --out . restore src
    python iq_build.py --out . build c5 --work tmp
    python iq_build.py --out . build s31 --work tmp
Each build uses its own fresh extraction. Run with the Python interpreter
of the activated ESP-IDF 6.1 checkout. No serial connection or flash action.
The ZIP is an internal build input, not a firmware release or an SDK.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent.parent.parent
DEMO = ROOT.parent.parent / "demo"
OUT = ROOT / "output/iq-build"
IDF = "fff9895c82d744c7237be8847347bdd1b07c6643"
SDR = "e74f2a470972ec163c247f1fe88d32e08579242a"
SOUP = "espsoup_iq/espsoup-firmware-espsoup"
UPSTREAM = {
    "espsoup_iq/source.zip": (
        "0a7a405b370b349c056184950aa54db4e6e92c04",
        "fd6a8da0403846385d03e89c83603a6b4ac592f64fb3e8d5b78982bd6c9d5aa8",
        SOUP,
    ),
    "espsoup_iq/esp-dsp.zip": (
        "a53a0756833c045311ea1d79a2badf495cdfde4c",
        "47d8198ae7fc3a3f114af3aa8424df2d8f3f5d7c23672a2b028c157f41245e0c",
        SOUP + "/components/esp-dsp",
    ),
    "esp_sdr/firmware/esp-sdr-source.zip": (
        SDR,
        "4b92e988dbddc70d39a37c1854098a4ba4075fa5d6d7a44259018ea84a4c04f6",
        "esp_sdr/source/esp-sdr-" + SDR,
    ),
}
LOCAL = {
    "espsoup_iq8": (
        "iq8_chain.h",
        "iq8_reverse.h",
        "iq8_probe.h",
        "iq8_pingpong.S",
        "iq8_pack.bsasm",
        "iq8_pack_wide.bsasm",
        "iq8_pack_14.bsasm",
    ),
    "s31_iq8_snapshot": (
        "LICENSE",
        "CMakeLists.txt",
        "sdkconfig.defaults",
        "main/CMakeLists.txt",
        "main/snapshot.c",
        "main/radio.inc",
    ),
}
TARGETS = {
    "c5": (
        SOUP,
        "esp_sdr",
        [
            "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults.esp32c5",
            "-DC5_IQ8_DEMO=ON",
            "-DC5_IQ8_REVERSE=ON",
        ],
    ),
    "s31": ("s31_iq8_snapshot", "s31_iq8_snapshot", []),
}
# The tree identity covers the local overlays as well as the upstream files.
# Do not trust a digest supplied solely by the archive being built.
ORIGINAL_TREE = "960a2104cf72ed683ebf8e486a3aabc4ff42311e730489a17a98ef75e2b92896"
TREE_SHA256 = "b38667aa86558dfcccd8dc5738221a1d21778c9ae8aa6ba5584a149a763251ff"
HISTORY = {
    "c5": (
        "espsoup_iq8/iq8-chain-sram.bin",
        "b3ff5ea789361e319df6dde550ac6640cfd201ca2dc7ba474b57a5ff250aec15",
    ),
    "s31": (
        "s31_iq8_snapshot/build-s31/s31_iq8_snapshot.bin",
        "db668cd79ae3b678b516a10de46a712ba8704441beb16a68d210739a9d0d9c90",
    ),
}
CHIP_IDS = {"c5": 0x17, "s31": 0x20}
COMMANDS = {
    "c5": (
        "SYNC %llu %c",
        "FREQ %u %c",
        "IQ8CHAINLONG %u %u %u %u %c",
        "missing %u check %u signature %u",
        "status %s crc %08lx",
    ),
    "s31": (
        "INFO",
        "S31SNAP %u %u %zu",
        "REC %u %u",
        "DATA %u %08lx %u %u %lld %u",
        "DMA_SEQUENCE",
        "FIFO_OVERFLOW",
    ),
}
REQUIRED_INPUTS = {
    "c5": (
        "-DC5_IQ8_REVERSE=1",
        "-DC5_IQ8_DEMO=1",
        "--wrap=gdma_connect",
        "--wrap=gdma_register_rx_event_callbacks",
        "sram_guard.ld",
        "iq8_pingpong.S",
        "iq8_pack.bsasm",
        "iq8_pack_14.bsasm",
        "iq8_pack_wide.bsasm",
    ),
    "s31": (
        "--wrap=phy_write_gain_mem",
        "--wrap=phy_set_channel_rfpll_freq",
        "--wrap=phy_set_rx_gain_cal_dc_new",
        "burst_gain_table.c",
        "rx_recalibration.c",
        "rx_calibration_state.c",
        "rx_calibration_link.cmake",
    ),
}
CONFIG = {
    "c5": {
        "ESPTOOLPY_FLASHSIZE": "2MB",
        "ESP_DEFAULT_CPU_FREQ_MHZ": 240,
        "SPIRAM_SPEED": 120,
        "ESP_CONSOLE_USB_SERIAL_JTAG": True,
        "ESP_SDR_UART_BAUD": 2000000,
        "ESP_MAIN_TASK_STACK_SIZE": 8192,
        "ESP_WIFI_STATIC_RX_BUFFER_NUM": 4,
    },
    "s31": {
        "ESPTOOLPY_FLASHSIZE": "16MB",
        "ESP_DEFAULT_CPU_FREQ_MHZ": 320,
        "SPIRAM_SPEED": 250,
        "SPIRAM_MODE_OCT": True,
        "ESP_CONSOLE_UART_DEFAULT": True,
        "ESP_PHY_DISABLE_PLL_TRACK": True,
        "ESP_WIFI_STATIC_RX_BUFFER_NUM": 2,
    },
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def tree_digest(files):
    return digest(json.dumps(files, sort_keys=True).encode())


def check_tree(files, *, original=False):
    if tree_digest(files) != (ORIGINAL_TREE if original else TREE_SHA256):
        raise ValueError("Unexpected source tree; review changes against IQ-100 first")


def image_info(target, image):
    # The ESP image header is 24 bytes followed by an 8-byte segment
    # header and esp_app_desc_t. The plain SHA-256 trailer is not a signature.
    if (
        len(image) < 208
        or image[0] != 0xE9
        or image[23] != 1
        or int.from_bytes(image[12:14], "little") != CHIP_IDS[target]
        or image[32:36] != bytes.fromhex("3254cdab")
        or hashlib.sha256(image[:-32]).digest() != image[-32:]
    ):
        raise ValueError(f"{target}: invalid app header, chip ID or image digest")

    def field(offset):
        return image[offset : offset + 32].split(b"\0", 1)[0].decode("ascii")

    if field(80) != TARGETS[target][1] or field(144) != "v6.1":
        raise ValueError(f"{target}: unexpected project or SDK version")
    missing = [s for s in COMMANDS[target] if s.encode() not in image]
    if missing:
        raise ValueError(f"{target}: missing app markers: {missing}")
    sha = digest(image)
    return {
        "sha256": sha,
        "bytes": len(image),
        "idf": field(144),
        "project": field(80),
        "project_version": field(48),
        "matches_history": sha == HISTORY[target][1],
        "markers": COMMANDS[target],
    }


def include(prefix, name):
    if name in ("LICENSE", "NOTICE"):
        return True
    if prefix == SOUP:
        return name in {
            "CMakeLists.txt",
            "sdkconfig.defaults",
            "sdkconfig.defaults.esp32c5",
            "burst_tx.h",
            "partitions.csv",
            "main/Kconfig.projbuild",
            "main/CMakeLists.txt",
            "main/sdkconfig.rename",
        } or name.startswith(
            (
                "main/common/",
                "main/diagnostics/",
                "main/families/c5_c6_c61/",
                "main/targets/esp32c5/",
            )
        )
    if prefix.endswith("/esp-dsp"):
        return name in {"CMakeLists.txt", "Kconfig", "idf_component.yml"} or (
            name.startswith("modules/")
            and (
                name.endswith(".h")
                or ("/test/" not in name and name.endswith((".S", ".c", ".cpp")))
            )
        )
    return name in {
        "main/targets/esp32s31/tuning.h",
        "main/common/burst_gain_table.c",
        "main/common/rx_calibration_link.cmake",
        "main/common/rx_recalibration.c",
        "main/common/rx_calibration_state.c",
    } or (name.startswith("main/common/") and name.endswith(".h"))


def sources(demo):
    files = {}
    patches = {}
    for path, (commit, expected, prefix) in UPSTREAM.items():
        if digest((demo / path).read_bytes()) != expected:
            raise ValueError(f"Unexpected upstream digest: {path}")
        with ZipFile(demo / path) as archive:
            if archive.comment.decode() != commit:
                raise ValueError(f"Unexpected upstream revision: {path}")
            for member in archive.infolist():
                name = member.filename.split("/", 1)[-1]
                if member.is_dir() or not include(prefix, name):
                    continue
                key = prefix + "/" + name
                original = archive.read(member)
                data = (demo / key).read_bytes()
                if data != original:
                    patches[key] = digest(original)
                files[key] = data
    for prefix, names in LOCAL.items():
        for name in names:
            key = prefix + "/" + name
            files[key] = (demo / key).read_bytes()
    return files, patches


def c5_candidate(files):
    """Exclude only the optional RTC job copy. 1797 does not set mask 0x10."""
    # The two IQ8 flags together overflow the historical LP RAM by 620 bytes.
    # Keep the 7168-pair staging tail, RTC stack, both RF banks and clock intact.
    # Reject the unsupported experiment before allocation rather than silently
    # substituting a different schedule. Retain exact source bytes for audit.
    chain = "espsoup_iq8/iq8_chain.h"
    probe = "espsoup_iq8/iq8_probe.h"
    for name in (chain, probe):
        files["baseline/" + name] = files[name]
    files[chain] = files[chain].replace(
        b"static RTC_NOINIT_ATTR iq8_chain_job_t iq8_chain_rtc_jobs[IQ8_CHAIN_RTC_JOBS];",
        b"/* CSI Lab IQ-100: optional RTC plan disabled, see iq8_probe.h. */",
    )
    files[probe] = (
        files[probe]
        .replace(
            b"    const unsigned mode = options & 7u;",
            b'    if (options & IQ8_CHAIN_RTC_PLAN) { reply("ERR iq8_chain_rtc_plan\\n"); return; }\n'
            b"    const unsigned mode = options & 7u;",
        )
        .replace(
            b"    if ((options & IQ8_CHAIN_RTC_PLAN) && jobs_count && jobs_count <= IQ8_CHAIN_RTC_JOBS) {\n"
            b"        memcpy(iq8_chain_rtc_jobs, jobs, jobs_count * sizeof(*jobs));\n"
            b"        jobs = iq8_chain_rtc_jobs;\n"
            b"    }\n",
            b"",
        )
    )


def seal(demo, out):
    files, patches = sources(demo)
    check_tree({k: digest(v) for k, v in files.items()}, original=True)
    c5_candidate(files)
    for target, (rel, expected) in HISTORY.items():
        if image_info(target, (demo / rel).read_bytes())["sha256"] != expected:
            raise ValueError(f"Historical app digest mismatch: {rel}")
    manifest = {
        "idf_commit": IDF,
        "upstream": UPSTREAM,
        "original_sha256": patches,
        "history": HISTORY,
        "tree_sha256": TREE_SHA256,
        "original_tree_sha256": ORIGINAL_TREE,
        "c5_overlay": "620-byte LP RAM overflow. Removed 864-byte RTC job array. "
        "Reject options & 16. The historical command uses options=1797. "
        "Original headers under baseline/; never substitute for a hardware test.",
        "local": LOCAL,
        "targets": TARGETS,
        "files": {k: digest(v) for k, v in files.items()},
    }
    check_tree(manifest["files"])
    manifest["rebuild"] = {
        "setup": "Activate ESP-IDF 6.1 at idf_commit. Set IDF_COMPONENT_MANAGER=0. "
        "Use a clean extraction outside of a Git worktree. Run each argv in its cwd.",
        "apps": {
            target: {
                "cwd": folder,
                "argv": ["idf.py", "-DIDF_TARGET=esp32" + target, *flags, "build"],
            }
            for target, (folder, _, flags) in TARGETS.items()
        },
        "limits": "For historical comparison only. No flash, no CSI or dual-slot layout. "
        "Inspect LICENSE and NOTICE in each source directory before redistribution.",
    }
    files["manifest.json"] = json.dumps(manifest, indent=2, sort_keys=True).encode()
    out.mkdir(parents=True, exist_ok=True)
    path = out / "sources.zip"
    with tempfile.TemporaryDirectory(dir=out) as temp:
        candidate = Path(temp) / "sources.zip"
        with ZipFile(candidate, "w") as archive:
            for name, data in sorted(files.items()):
                archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
        candidate.replace(path)
    print(path, digest(path.read_bytes()), len(files), len(patches))


def restore(path, dest):
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        files = manifest["files"]
        if sorted(archive.namelist()) != sorted([*files, "manifest.json"]):
            raise ValueError("Unlisted or duplicated members")
        check_tree(files)
        for name, expected in files.items():
            if (
                "\\" in name
                or ":" in name
                or {"", ".", ".."}.intersection(name.split("/"))
            ):
                raise ValueError(f"Invalid path: {name}")
            if digest(archive.read(name)) != expected:
                raise ValueError(f"Digest mismatch: {name}")
        dest.mkdir(parents=True, exist_ok=False)
        archive.extractall(dest)


def check_config(target, config, ninja):
    expected = {
        "IDF_TARGET": "esp32" + target,
        "COMPILER_OPTIMIZATION_PERF": True,
        "ESP_PHY_DEBUG": True,
        "ESP_PHY_ENABLE_CERT_TEST": True,
        "ESPTOOLPY_FLASHFREQ": "80m",
        "SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY": False,
        "FREERTOS_HZ": 1000,
        **CONFIG[target],
    }
    wrong = [key for key, value in expected.items() if config.get(key) != value]
    missing = [s for s in REQUIRED_INPUTS[target] if s not in ninja]
    if wrong or missing:
        raise ValueError(
            f"{target}: config mismatch {wrong}, build inputs missing {missing}"
        )
    return expected


def memory_limits(target, table, app_bytes, linker_map):
    # Check the actual generated partition table, not just the declared flash size.
    apps = []
    for pos in range(0, len(table) - 31, 32):
        magic, kind, subtype, start, size = struct.unpack_from("<HBBII", table, pos)
        if magic != 0x50AA:
            break
        if kind == 0:
            apps.append((subtype, start, size))
    if len(apps) != 1 or apps[0][0] != 0 or apps[0][2] < app_bytes:
        raise ValueError(
            "Expected one factory partition large enough for the candidate"
        )
    _, start, size = apps[0]
    result = {
        "factory_offset": start,
        "factory_bytes": size,
        "app_free_bytes": size - app_bytes,
    }
    if target == "c5":
        for symbol in ("_iram_end", "_data_end", "_bss_end"):
            match = re.search(rf"(0x[0-9a-fA-F]+)\s+{symbol} =", linker_map)
            if match is None or int(match[1], 16) > 0x40820000:
                raise ValueError(f"C5 SRAM guard failed: {symbol}")
            result[symbol] = match[1]
        result["bss_to_rf_bank_bytes"] = 0x40820000 - int(result["_bss_end"], 16)
        region = re.search(r"(?m)^lp_ram_seg\s+(0x[\da-f]+)\s+(0x[\da-f]+)", linker_map)
        end = re.search(r"(0x[\da-f]+)\s+_rtc_noinit_end =", linker_map)
        if not region or not end:
            raise ValueError("Missing C5 LP RAM bounds")
        free = int(region[1], 16) + int(region[2], 16) - int(end[1], 16)
        if free < 0:
            raise ValueError(f"C5 LP RAM overflowed by {-free} bytes")
        result["rtc_noinit_to_lp_end_bytes"] = free
    return result


def report(target, out, run):
    src = run / "src"
    manifest = json.loads((src / "manifest.json").read_bytes())
    # The first S31 candidate was built before the C5-only overlay was added.
    # Both approved trees contain exactly the same S31 source files.
    original = target == "s31" and tree_digest(manifest["files"]) == ORIGINAL_TREE
    check_tree(manifest["files"], original=original)
    check_tree(
        {name: digest((src / name).read_bytes()) for name in manifest["files"]},
        original=original,
    )
    build_dir = run / "b"
    description = json.loads((build_dir / "project_description.json").read_bytes())
    folder, name, flags = TARGETS[target]
    if (
        Path(description["project_path"]).resolve() != (src / folder).resolve()
        or description["target"] != "esp32" + target
    ):
        raise ValueError("Build did not use the expected isolated project")
    check_idf(Path(description["idf_path"]))
    config = json.loads((build_dir / "config/sdkconfig.json").read_bytes())
    ninja = (build_dir / "build.ninja").read_text(encoding="utf-8")
    inputs = check_config(target, config, ninja)
    image = build_dir / (name + ".bin")
    data = image.read_bytes()
    info = image_info(target, data)
    if target == "c5" and b"ERR iq8_chain_rtc_plan" not in data:
        raise ValueError("C5 RTC experiment rejection missing")
    memory = memory_limits(
        target,
        (build_dir / "partition_table/partition-table.bin").read_bytes(),
        info["bytes"],
        (build_dir / (name + ".map")).read_text(encoding="utf-8", errors="replace"),
    )
    result = {
        "target": target,
        "image": info,
        "historical_sha256": HISTORY[target][1],
        "source_tree": tree_digest(manifest["files"]),
        "source_manifest_sha256": digest((src / "manifest.json").read_bytes()),
        "idf_commit": IDF,
        "effective_config": inputs,
        "memory": memory,
        "build_inputs": REQUIRED_INPUTS[target],
        "flags": flags,
        "build_dir": str(build_dir),
        "hardware_tested": False,
        "layout": "historical single application, not a dual-slot flash bundle",
    }
    destination = out / (target + "-" + info["sha256"][:16])
    destination.mkdir(parents=True, exist_ok=True)
    for path in (
        image,
        src / "manifest.json",
        run / "build.log",
        src / folder / "sdkconfig",
    ):
        shutil.copyfile(path, destination / path.name)
    (destination / "report.json").write_text(
        json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    print(destination, info["bytes"], info["sha256"], flush=True)


def check_idf(idf):
    rev = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=idf, text=True
    ).strip()
    if rev != IDF:
        raise ValueError(f"Expected IDF {IDF}, found {rev}")


def build(target, out, work):
    if not os.getenv("IDF_PATH"):
        raise ValueError("Activate ESP-IDF v6.1 first")
    idf = Path(os.environ["IDF_PATH"])
    check_idf(idf)
    work.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="iq-build", dir=work))
    restore(out / "sources.zip", run / "src")
    source, _, flags = TARGETS[target]
    cwd = run / "src" / source
    # Keep ESP-IDF from deriving the demo application's version from the
    # surrounding CSI Lab repository when the work dir happens to be inside it.
    env = dict(
        os.environ,
        IDF_COMPONENT_MANAGER="0",
        PYTHONUTF8="1",
        GIT_CEILING_DIRECTORIES=str(run),
        IDF_CCACHE_ENABLE="0",
        IDF_PY_BUILD_JOBS=os.environ.get("IDF_PY_BUILD_JOBS", "4"),
    )
    cmd = [
        sys.executable,
        str(idf / "tools/idf.py"),
        "-B",
        str(run / "b"),
        "-DIDF_TARGET=esp32" + target,
        *flags,
        "build",
    ]
    print(run, cmd, flush=True)
    with (run / "build.log").open("wb") as log:
        process = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        print("idf.py PID", process.pid, flush=True)
        if process.wait():
            raise RuntimeError(f"Build failed: {run / 'build.log'}")
    report(target, out, run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("seal")
    create.add_argument("--demo", type=Path, default=DEMO)
    extract = sub.add_parser("restore")
    extract.add_argument("dest", type=Path)
    inspect = sub.add_parser("report")
    inspect.add_argument("target", choices=TARGETS)
    inspect.add_argument("run", type=Path)
    compile_app = sub.add_parser("build")
    compile_app.add_argument("target", choices=TARGETS)
    compile_app.add_argument("--work", type=Path, default=ROOT / "tmp")
    args = parser.parse_args()
    if args.action == "seal":
        seal(args.demo, args.out)
    elif args.action == "restore":
        restore(args.out / "sources.zip", args.dest)
    elif args.action == "report":
        report(args.target, args.out, args.run.resolve())
    else:
        build(args.target, args.out, args.work.resolve())


if __name__ == "__main__":
    main()
