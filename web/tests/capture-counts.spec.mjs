import { test, expect } from "@playwright/test";
import { sealedCounts, publishedCounts } from "../src/captureCounts.ts";
import { cacheTarget } from "../src/devices.ts";

const a = {
  role: "A",
  record_count: 121,
  valid_count: 121,
  unmatched_count: 0,
};
const archive = {
  status: "accepted",
  target_count: 100,
  matched: 121,
  items: [a],
};

test("单路采集实收 121 包，正式选取 100 包，其余有效包保留", () => {
  const counts = sealedCounts(archive);
  expect(counts).toEqual({
    paired: false,
    target: 100,
    received: 121,
    selected: 100,
    extra: 21,
    replay: 100,
  });
  expect(publishedCounts(a, 100)).toEqual(counts);
  expect(publishedCounts({ ...a, record_count: 125 }, 100).extra).toBe(21);
  expect(publishedCounts({ role: "A" }, 100)).toBeUndefined();
});

test("双路只计算完整同包的冗余，不计未配对或无效包", () => {
  const items = [
    { ...a, unmatched_count: 8 },
    { role: "B", record_count: 124, valid_count: 116, unmatched_count: 3 },
  ];
  const group = { ...archive, status: "pending_review", items, matched: 113 };
  expect(sealedCounts(group)).toEqual({
    paired: true,
    target: 100,
    received: 113,
    selected: 100,
    extra: 13,
    replay: 100,
  });
  for (const i of items) expect(publishedCounts(i, 100).extra).toBe(13);
  expect(sealedCounts({ ...group, status: "rejected" }).extra).toBe(13);
  const incomplete = sealedCounts({ ...group, status: "incomplete" });
  expect(incomplete).toMatchObject({
    selected: null,
    extra: null,
    replay: 124,
  });
  expect(sealedCounts({ ...group, status: "collecting" })).toMatchObject({
    selected: null,
    extra: null,
  });
  expect(
    sealedCounts({
      ...archive,
      status: "incomplete",
      matched: 85,
      items: [{ ...a, valid_count: 85 }],
    }),
  ).toMatchObject({ selected: null, extra: null, replay: 85 });
});

test("无线缓存目标服从 Hub 上限及最近核验，不能把冗余空间加入目标", () => {
  const link = {
    path: "cache",
    state: "verified",
    cache_capacity: 1228,
    check: { capacity: 1228 },
  };
  expect(cacheTarget([link], 1024)).toBe(1024);
  const previous = { ...link, check: { capacity: 128 } };
  expect(cacheTarget([link, previous], 1024)).toBe(128);
  expect(cacheTarget([{ ...previous, state: "unverified" }], 1024)).toBe(1024);
  expect(cacheTarget([], 1024)).toBeUndefined();
});
