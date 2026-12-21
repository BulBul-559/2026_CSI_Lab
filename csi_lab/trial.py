"""Bounded, in-memory test only. No preview, item upload or run API."""

from .frames import Frame, index_events

TARGET = 20


class Trial:
    def __init__(self, p):
        self.config = p["config"]
        self.lanes = {role: [] for role in p["assigned_items"]}
        self.identity = (p["generation"], p["frame_epoch"], p["config_hash"])

    def append(self, rows):
        for role, batch in rows.items():
            lane = self.lanes[role]
            if len(lane) + len(batch) > 2048:
                raise ValueError("试发超出临时缓冲限制")
            for row in batch:
                lane.append(Frame.from_wire(len(lane), row))

    def report(self, summary):
        out = {}
        for role, lane in self.lanes.items():
            config = self.config
            index = index_events(
                {role: lane},
                target=TARGET,
                channel=config["channel"],
                fmt=config["fmt"],
                length=config["length"],
                secondary=config["secondary"],
            )
            events = [[e["seq"], e["tx_us"]] for e in index["events"]]
            if summary[role].get("cache_count", len(lane)) != len(lane):
                raise ValueError("试发缓存未完整读回")
            out[role] = {
                "received": len(lane),
                "excluded": len(index["excluded"][role]),
                "crc_errors": summary[role].get("crc_errors", 0),
                "events": events,
            }
        return out
