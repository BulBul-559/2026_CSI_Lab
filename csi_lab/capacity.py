"""Shared CSI limits for the standalone Agent, the Hub and the planner."""

WIRED_TARGET = 5000
CACHE_TARGET = 1024


def cache_slots(target):
    """Leave space for dropped / unpaired frames above the official window."""
    return target + max(8, target // 5)


def cache_duration_ms(target, period_us, capacity):
    slots = min(cache_slots(target), capacity)
    return slots * period_us / 1000 + 40


def drain_timeout_ms(target, cached_receivers):
    if not cached_receivers:
        return 15000
    # Both C5s use the same bridge. Allow 100 ms per slot in the worst case
    # (RANGE window reduced to one), plus the final block and its receipt.
    return max(60000, 15000 + 100 * cache_slots(target) * cached_receivers)


RANGE_FIRMWARE = "0.5.0"
DUAL_CSI_FIRMWARE = "0.6.0"
RANGE_PROTOCOL = 3


def range_issue(info):
    # Earlier development builds shared the version string, but exposed
    # multiple protocols and cannot answer a read-only RANGE status request.
    if not info:
        return (
            "未确认 RANGE 能力，请重新检测设备，旧固件请升级到 "
            + RANGE_FIRMWARE
            + " 专用版"
        )
    if info.get("protocols") != [RANGE_PROTOCOL] or info.get("firmware") not in (
        RANGE_FIRMWARE,
        DUAL_CSI_FIRMWARE,
    ):
        return "固件不兼容，请统一升级参与板卡并确认 CSI 应用仅支持 RANGE v3"
    return None
