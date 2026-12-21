"""CSB1 transport, legacy Q/I conversion and packet provenance."""

from base64 import b64decode, b64encode
from dataclasses import dataclass
from itertools import pairwise
from struct import Struct

HEADER = Struct("<4sHHI")
RECORD = Struct("<IIIIQHBBBBbbB3s")
MAX_BYTES = HEADER.size + 256 * (RECORD.size + 508)
MASK = (1 << 32) - 1


@dataclass(frozen=True, slots=True)
class Frame:
    source_index: int
    seq: int
    tx_us: int
    drops: int
    arrival_mono_us: int | None
    fmt: int
    ch: int
    secondary: int
    invalid: int
    rssi: int
    noise_floor: int | None
    qi: bytes

    @classmethod
    def from_wire(cls, index, row, arrival=None):
        seq, stamp, fmt, size, ch, sec, rssi, bad, qi, drops, *noise = row
        raw = b64decode(qi, validate=True)
        if len(noise) > 1 or len(raw) != size or not 1 <= size <= 508:
            raise ValueError("CSI 长度或元数据不符")
        return cls(
            index,
            seq,
            stamp,
            drops,
            arrival,
            fmt,
            ch,
            sec,
            bad,
            rssi,
            noise[0] if noise else None,
            raw,
        )

    def wire(self):
        return [
            self.seq,
            self.tx_us,
            self.fmt,
            len(self.qi),
            self.ch,
            self.secondary,
            self.rssi,
            self.invalid,
            b64encode(self.qi).decode(),
            self.drops,
            self.noise_floor,
        ]


def pack(frames):
    if not 1 <= len(frames) <= 256:
        raise ValueError("CSB1 需要 1 至 256 条记录")
    buf = bytearray(HEADER.pack(b"CSB1", 1, HEADER.size, len(frames)))
    for i, f in enumerate(frames):
        if f.source_index != frames[0].source_index + i or not 1 <= len(f.qi) <= 508:
            raise ValueError("下标不连续或载荷长度无效")
        flags = int(f.noise_floor is not None) + 2 * int(f.arrival_mono_us is not None)
        buf.extend(
            RECORD.pack(
                f.source_index,
                f.seq,
                f.tx_us,
                f.drops,
                f.arrival_mono_us or 0,
                len(f.qi),
                f.fmt,
                f.ch,
                f.secondary,
                f.invalid,
                f.rssi,
                f.noise_floor or 0,
                flags,
                bytes(3),
            )
        )
        buf.extend(f.qi)
    return bytes(buf)


def unpack(data):
    if not HEADER.size <= len(data) <= MAX_BYTES:
        raise ValueError("块大小不符")
    magic, version, pos, n = HEADER.unpack_from(data)
    if (magic, version, pos) != (b"CSB1", 1, HEADER.size) or not 1 <= n <= 256:
        raise ValueError("CSB1 块头异常")
    frames = []
    for _ in range(n):
        if pos + RECORD.size > len(data):
            raise ValueError("记录头截断")
        (
            ix,
            seq,
            stamp,
            drops,
            arrival,
            length,
            fmt,
            ch,
            sec,
            bad,
            rssi,
            noise,
            flags,
            pad,
        ) = RECORD.unpack_from(data, pos)
        pos += RECORD.size
        if not 1 <= length <= 508 or pos + length > len(data):
            raise ValueError("载荷长度错误")
        if (
            flags > 3
            or any(pad)
            or (not flags & 1 and noise)
            or (not flags & 2 and arrival)
        ):
            raise ValueError("无效标志或保留字段非零")
        if frames and ix != frames[-1].source_index + 1:
            raise ValueError("原始下标不连续")
        frames.append(
            Frame(
                ix,
                seq,
                stamp,
                drops,
                arrival if flags & 2 else None,
                fmt,
                ch,
                sec,
                bad,
                rssi,
                noise if flags & 1 else None,
                bytes(data[pos : pos + length]),
            )
        )
        pos += length
    if pos != len(data):
        raise ValueError("块尾多余字节")
    return frames


def window_continuity(index):
    """Count holes between selected endpoints, keeping the sealed index unchanged."""
    events = index["events"]
    selected = [i for i, e in enumerate(events) if e["window_no"]]
    if len(selected) < 2:
        return None
    first, last = selected[0], selected[-1]
    roles = list(events[first]["source_index"])
    missing_only = {role: 0 for role in roles}
    # The union is ordered and unique. Every absent union entry is missing
    # from all receivers. No need to enumerate the uint32 sequence range.
    span = ((events[last]["seq"] - events[first]["seq"]) & MASK) + 1
    missing_all = span - (last - first + 1)
    for event in events[first + 1 : last]:
        absent = [role for role, i in event["source_index"].items() if i is None]
        if len(absent) == 1:
            missing_only[absent[0]] += 1
    jumps = longest = 0
    for a, b in pairwise(selected):
        jumps += ((events[b]["seq"] - events[a]["seq"]) & MASK) > 1
        longest = max(longest, (events[b]["tx_us"] - events[a]["tx_us"]) & MASK)
    return {
        "selected": len(selected),
        "first_seq": events[first]["seq"],
        "last_seq": events[last]["seq"],
        "missing": span - len(selected),
        "jumps": jumps,
        "missing_only": missing_only,
        "missing_all": missing_all,
        "max_gap_us": longest,
    }


def index_events(
    lanes, *, target, channel, fmt, length, secondary=None, max_span_us=2_500_000_000
):
    """Only call on one validated session and frame_epoch, with all expected roles."""
    if not lanes or target < 1 or not 0 < max_span_us <= MASK:
        raise ValueError("配对参数错误")
    entries = {}
    excluded = {role: [] for role in lanes}
    for role, frames in lanes.items():
        for i, f in enumerate(frames):
            if i != f.source_index:
                raise ValueError("归档实收下标不连续")
            key = (f.seq, f.tx_us)
            if f.invalid:
                reason = "invalid"
            elif f.ch != channel or (
                secondary is not None and f.secondary != secondary
            ):
                reason = "channel"
            elif f.fmt != fmt or len(f.qi) not in (length, length + 2):
                reason = "format"
            elif role in entries.get(key, {}):
                reason = "duplicate"
            else:
                entries.setdefault(key, {})[role] = i
                continue
            excluded[role].append({"source_index": i, "reason": reason})
    pivot = next(iter(entries), (0, 0))[0]

    def distance(key):
        return ((key[0] - pivot + (1 << 31)) & MASK) - (1 << 31)

    keys = sorted(entries, key=distance)
    if keys and distance(keys[-1]) - distance(keys[0]) >= 1 << 31:
        raise ValueError("发射序号跨度有歧义")
    elapsed = matched = gaps = 0
    events = []
    for j, (seq, stamp) in enumerate(keys):
        if j:
            prev_seq, prev_ts = keys[j - 1]
            step = (seq - prev_seq) & MASK
            elapsed += (stamp - prev_ts) & MASK
            if not step or elapsed > max_span_us:
                raise ValueError("序号冲突或时间跨度不符合本轮配置")
            gaps += step - 1
        entry = entries[seq, stamp]
        complete = len(entry) == len(lanes)
        if complete:
            matched += 1
        window = matched if complete and matched <= target else None
        events.append(
            {
                "seq": seq,
                "tx_us": stamp,
                "relative_us": elapsed,
                "source_index": {k: entry.get(k) for k in lanes},
                "window_no": window,
                "status": "selected"
                if window
                else "extra"
                if complete
                else "unmatched",
            }
        )
    return {
        "version": 1,
        "target": target,
        "matched": matched,
        "selected": min(matched, target),
        "sequence_gaps": gaps,
        "events": events,
        "excluded": excluded,
    }
