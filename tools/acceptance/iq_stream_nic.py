"""Read Windows direct-link counters outside the timing-critical ESR2 capture."""

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from csi_lab.hardware.iq_stream_bench import LOCAL

from .iq_wired import _private

# No user-supplied values or network configuration in the PowerShell program.
_QUERY = r"""
$ErrorActionPreference = 'Stop'
$addr = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress '169.254.195.89')
if ($addr.Count -ne 1 -or $addr[0].AddressState -ne 'Preferred') { throw 'Address not ready' }
$adapter = @(Get-NetAdapter -InterfaceIndex $addr[0].InterfaceIndex)
if ($adapter.Count -ne 1 -or $adapter[0].Status -ne 'Up') { throw 'No dedicated link' }
$stats = @($adapter[0] | Get-NetAdapterStatistics)
if ($stats.Count -ne 1) { throw 'No dedicated counters' }
[pscustomobject]@{
    ip = $addr[0].IPAddress
    index = $adapter[0].InterfaceIndex
    guid = $adapter[0].InterfaceGuid
    mac = ($adapter[0].MacAddress -replace '[:-]', '').ToLowerInvariant()
    speed = $adapter[0].ReceiveLinkSpeed
    values = @($stats[0].ReceivedUnicastPackets, $stats[0].ReceivedDiscardedPackets, $stats[0].ReceivedPacketErrors)
} | ConvertTo-Json -Compress
"""


@dataclass(frozen=True)
class Reading:
    guid: UUID
    index: int
    values: tuple[int, int, int]


def _read():
    if sys.platform != "win32":
        raise OSError("网卡计数采集仅支持 Windows")
    shell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    try:
        out = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", _QUERY],
            capture_output=True,
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=15,
        )
        return json.loads(out.stdout)
    except (subprocess.SubprocessError, ValueError) as exc:
        raise OSError("读取直连网卡计数失败") from exc


def counters(mac):
    data = _read()
    if not isinstance(data, dict) or not data:
        raise ValueError("直连网卡回执无效")
    index, values = data.get("index"), data.get("values")
    if (
        data.get("ip") != LOCAL
        or data.get("mac") != mac
        or data.get("speed") != 1_000_000_000
        or type(index) is not int
        or index <= 0
        or not isinstance(data.get("guid"), str)
        or not isinstance(values, list)
        or len(values) != 3
        or any(type(n) is not int or not 0 <= n < 2**64 for n in values)
    ):
        raise ValueError("直连网卡身份、速率或计数无效")
    guid = UUID(data["guid"])
    if not guid.int:
        raise ValueError("直连网卡标识无效")
    return Reading(guid, index, tuple(values))


def save(out, epoch, before, after):
    if type(epoch) is not int or not 0 < epoch < 2**32:
        raise ValueError("录制标识无效，无法关联计数")
    if before.index != after.index or before.guid != after.guid:
        reason = "adapter_changed"
    elif any(b < a for a, b in zip(before.values, after.values, strict=True)):
        reason = "counter_decreased"
    else:
        reason = None
    if reason:
        # Preserve why the comparison failed without combining counters
        # across interfaces or exporting their GUIDs, MACs or names.
        _private(
            out / "nic-unavailable.json",
            {"run_epoch": epoch, "reason": reason},
        )
        raise ValueError(
            "网卡标识发生变化，无法计算增量"
            if reason == "adapter_changed"
            else "网卡计数回退，无法计算增量"
        )
    _private(
        out / "nic.json",
        {
            "run_epoch": epoch,
            "same_adapter": True,
            "before": before.values,
            "after": after.values,
        },
    )
