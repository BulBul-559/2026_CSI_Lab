export type ItemCounts = {
  role: string;
  record_count: number;
  valid_count: number;
  unmatched_count: number;
};

type PackageCounts = {
  status: string;
  target_count: number;
  matched: number;
  items: ItemCounts[];
};

// Only a complete event can be extra. Invalid and unmatched packets remain
// attributable to their own receivers, even if a link exceeded the target.
export function sealedCounts(group: PackageCounts) {
  const { items, target_count: target, matched, status } = group;
  const paired = items.length > 1;
  const complete =
    ["pending_review", "accepted", "rejected"].includes(status) &&
    matched >= target;
  return {
    paired,
    target,
    received: paired ? matched : items[0].record_count,
    selected: complete ? target : null,
    extra: complete ? matched - target : null,
    // Incomplete archives replay the full event union. For two receivers
    // this includes every matched pair once and both unmatched tails.
    replay: complete
      ? target
      : matched + items.reduce((n, i) => n + i.unmatched_count, 0),
  };
}

// An exported H5 source describes a single accepted lane. Older files
// may not contain enough counters to distinguish extra and unmatched rows.
export function publishedCounts(item?: ItemCounts, target?: number) {
  if (
    !item ||
    !target ||
    ![item.record_count, item.valid_count, item.unmatched_count].every(
      Number.isInteger,
    )
  )
    return;
  const matched = item.valid_count - item.unmatched_count;
  if (
    matched < target ||
    item.unmatched_count < 0 ||
    item.valid_count > item.record_count
  )
    return;
  return sealedCounts({
    items: [item],
    target_count: target,
    matched,
    status: "accepted",
  });
}

export type SealedCounts = ReturnType<typeof sealedCounts>;
