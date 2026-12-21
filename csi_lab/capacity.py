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
    # Both C5s use the same bridge. Budget up to 100 ms per indexed PULL
    # including radio retries plus time for the last block and its receipt.
    return max(60000, 15000 + 100 * cache_slots(target) * cached_receivers)
