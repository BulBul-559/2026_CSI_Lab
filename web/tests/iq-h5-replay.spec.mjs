import { test, expect } from "@playwright/test";
test.skip(!!process.env.LAB_TEST_CODE, "使用隔离本机的免登录入口");

const root = "/api/v1/iq/replay/files",
  first = "a".repeat(64),
  second = "b".repeat(64);
const items = [
  { sha256: first, name: "双路台架-" + "a".repeat(60) + ".h5" },
  { sha256: second, name: "监听审核.h5" },
];
const quality = {
  warnings: [],
  rms_dbfs: -34.5,
  dc_i: 0.1,
  dc_q: -0.5,
  clip_ratio: 0,
  imbalance_db: 0.1,
};
function segment(index, receiver, round_id = "1") {
  return {
    index,
    receiver,
    round_id,
    segment_id: "1",
    role: "UE",
    model: receiver === 1 ? "C5" : "S31",
    sample_count: 179456,
    first_sample: 0,
    rate_hz: 20000000,
    center_hz: 2462000000,
    duration_ms: 8.9728,
    valid_range: [0, 179456],
    gaps: [],
    order: receiver === 1 ? "QI" : "IQ",
    order_verified: false,
    quality,
    events: [],
    location_code: "U00" + receiver,
    planned_xyz_m: [receiver, 2, 0.55],
  };
}
function report(key) {
  const doc = {
    schema: "iq-h5/1",
    sha256: key,
    sample_sync_verified: false,
    absolute_time_verified: false,
  };
  if (key === first) {
    const segments = [segment(0, 1), segment(1, 2)];
    for (const s of segments) {
      const offset = s.receiver === 1 ? 0 : 1189;
      s.events = [
        {
          id: "A",
          role: "marker",
          slot_id: 0,
          first: 20000 + offset,
          end: 22896 + offset,
        },
        {
          id: "D1",
          role: "target",
          slot_id: 1,
          first: 40000 + offset,
          end: 42896 + offset,
        },
      ];
    }
    return {
      ...doc,
      source: "iq-anchor-dual-bench",
      state: "unreviewed",
      purpose: "research",
      segments,
      same_event_verified: true,
      relative_fit_supported: false,
      reviews: [],
    };
  }
  return {
    ...doc,
    source: "listen",
    purpose: "reviewed_snapshot",
    state: "accepted",
    same_event_verified: false,
    relative_fit_supported: false,
    segments: [
      segment(0, 1),
      {
        ...segment(1, 1, "2"),
        order_verified: true,
        segment_id: "s2",
        first_sample: 1000,
        gaps: [[0, 1000]],
        quality: { ...quality, warnings: ["直流偏置超过满量程的 10%"] },
      },
    ],
    reviews: [
      {
        decision: "accepted",
        created_at: 1767225600000,
        note: "已人工复核 · <b>按原样显示</b>",
      },
    ],
  };
}

function wave(s) {
  return {
    ...s,
    crc32: s.receiver === 1 ? "11111111" : "22222222",
    sha256: "c".repeat(64),
    verified: true,
    waveform: {
      time_ms: [0, 4],
      i_min: [-7, -10],
      i_max: [1, 3],
      q_min: [-5, -9],
      q_max: [3, 8],
    },
    spectrum: { freq_hz: [-1e6, 1e6], dbfs: [-49, -51] },
    stft: {
      freq_hz: [-1e6, 1e6],
      time_ms: [0, 4],
      dbfs: [
        [-49, -52],
        [-51, -50],
      ],
      nfft: 2,
    },
  };
}

function spool(key) {
  const complete = key === second;
  const gaps = complete
    ? []
    : [
        [0, 672],
        [2016, 2688],
      ];
  const ranges = complete
    ? [[0, 1344]]
    : [
        [672, 1344],
        [2688, 672],
      ];
  return {
    ...report(key),
    source: "s31-esr2-spool",
    state: "unreviewed",
    purpose: "research",
    reviews: [],
    same_event_verified: false,
    stream: {
      recorded_pairs: complete ? 1344 : 2016,
      missing_pairs: complete ? 0 : 1344,
      longest_pairs: 1344,
      gaps: gaps.length,
      start_known: complete,
      end_known: complete,
      complete,
      simulated: !complete,
      stop_confirmed: complete,
    },
    segments: ranges.map(([start, count], index) => ({
      ...segment(index, 1),
      model: "S31",
      role: null,
      location_code: null,
      planned_xyz_m: null,
      segment_id: String(index + 1),
      first_sample: start,
      sample_count: count,
      duration_ms: count / 20000,
      valid_range: [0, count],
      gaps,
    })),
  };
}
async function open(page, hook, stationHook) {
  const requests = [],
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (new URL(r.url()).pathname.startsWith("/api/v1/iq/"))
      expect(r.method()).toBe("GET");
  });
  await page.route("**" + root + "**", async (route) => {
    const [key, index] = new URL(route.request().url()).pathname
      .slice(root.length + 1)
      .split("/segments/");
    if (key.endsWith("/station")) {
      const response = await stationHook?.(key);
      return route.fulfill(
        response ?? {
          json: {
            status: "unlinked",
            matched: false,
            reason: "文件未携带站次绑定。",
            research_only: true,
            updates_progress: false,
            station: null,
          },
        },
      );
    }
    requests.push([key, index]);
    const json = !key
      ? { items }
      : index === undefined
        ? report(key)
        : wave(report(key).segments[Number(index)]);
    const response = await hook?.(key, index, json);
    await route.fulfill(response ?? { json });
  });
  await page.goto("/#observe");
  await page.getByRole("link", { name: "IQ 回放" }).click();
  const panel = page.getByRole("region", { name: "IQ H5 回放" });
  return {
    panel,
    requests,
    errors,
    file: panel.getByLabel("回放文件"),
    lane: panel.getByLabel("接收路与数据段"),
  };
}

test("H5 显式打开，切换接收路、轮次与双主题，始终只读", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  const { panel, file, lane, requests, errors } = await open(page);
  await expect(file).toBeVisible();
  expect(requests).toEqual([["", undefined]]);
  await expect(panel.locator("canvas")).toHaveCount(0);
  await file.selectOption(first);
  await expect(panel.locator(".iqPlots canvas")).toHaveCount(3);
  await expect(panel).toContainText("完整性已核对 · CRC32 11111111");
  await expect(panel).toContainText("QI · 顺序未标定");
  await expect(panel).toContainText("U001");
  await expect(panel).toContainText("已核对同一事件");
  await expect(panel).toContainText("相对拟合未通过");
  await expect(panel).toContainText("不能证明硬件同步");
  const target = panel.getByRole("row").filter({ hasText: "D1" });
  await expect(target).toContainText("-59.45");
  await expect(panel).toContainText("接收 1 减接收 2");
  await lane.selectOption("1");
  await expect(panel).toContainText("CRC32 22222222");
  await expect(target).toContainText("+59.45");
  await expect(panel).toContainText("接收 2 减接收 1");
  await expect(panel).toContainText("XYZ 2 / 2 / 0.55 m");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await expect
      .poll(() => panel.evaluate((e) => e.scrollWidth - e.clientWidth))
      .toBeLessThanOrEqual(1);
    await expect(panel.getByRole("img", { name: "时频图" })).toBeVisible();
  }
  await file.selectOption(second);
  await expect(panel.getByRole("table")).toHaveCount(0);
  await panel.getByLabel("轮次").selectOption("2");
  await expect(panel).toContainText("第 2 轮");
  await expect(panel).toContainText("QI · 顺序已标定");
  await expect(panel).toContainText("本轮有 1 处缺口");
  await expect(panel).toContainText("直流偏置超过满量程的 10%");
  await panel.getByText(/审核记录（1）/).click();
  await expect(panel.getByText("已人工复核 · <b>按原样显示</b>")).toBeVisible();
  await panel.getByText("样本范围与文件指纹").click();
  await expect(panel.getByText(/段首在本轮的样本序号 1000/)).toBeVisible();
  await expect
    .poll(() => panel.evaluate((e) => e.scrollWidth - e.clientWidth))
    .toBeLessThanOrEqual(1);
  expect(requests).toEqual([
    ["", undefined],
    [first, undefined],
    [first, "0"],
    [first, "1"],
    [second, undefined],
    [second, "0"],
    [second, "1"],
  ]);
  expect(errors).toEqual([]);
});

test("单轮无线监听只读回放，切回多轮审核包时恢复轮次并清除无线摘要", async ({
  page,
}) => {
  const roundId = "1357924680";
  const capture = {
    ...segment(0, 1, roundId),
    role: null,
    location_code: null,
    planned_xyz_m: null,
    order: "IQ",
    quality: {
      ...quality,
      clip_ratio: 0.00265,
      warnings: ["削顶样本对占比达到 0.1%"],
    },
  };
  const checks = [];
  const { panel, file, lane, requests, errors } = await open(
    page,
    (key, index) => {
      if (!key)
        return {
          json: {
            items: [
              { sha256: first, name: "C5-CH11-无线研究快照.h5" },
              items[1],
            ],
          },
        };
      if (key !== first) return;
      if (index !== undefined) return { json: wave(capture) };
      return {
        json: {
          ...report(second),
          sha256: first,
          purpose: "research",
          state: "unreviewed",
          segments: [capture],
          reviews: [],
          remote: {
            total_blocks: 2244,
            repair_blocks: 7,
            duration_ms: 18765.8,
          },
        },
      };
    },
    (key) => {
      checks.push(key);
    },
  );
  const round = panel.getByLabel("轮次");
  const summary = panel.getByLabel("无线回读记录");
  await file.selectOption(first);
  await expect(summary).toContainText("无线回读 18.77 秒");
  await expect(summary).toContainText("共 2244 块 · 补读 7 块");
  await expect(summary).toContainText("窗外有管理通信 · 采样静默未验证");
  await expect(panel).toContainText("监听采集 · 研究用 · 未审核");
  await expect(panel).toContainText("IQ · 顺序未标定");
  await expect(panel).toContainText("削顶样本对占比达到 0.1%");
  await expect(panel).not.toContainText(/计划位置|已通过|审核记录|窗内事件/);
  await expect(panel).not.toContainText(roundId);
  await expect(panel.getByRole("combobox")).toHaveCount(2);
  await expect(round).toHaveCount(0);
  await expect(lane).toContainText("接收 1 · C5 · 段 1");
  await expect(panel.locator(".iqPlots canvas")).toHaveCount(3);
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await expect(summary).toBeVisible();
    await expect(file).toBeVisible();
    await expect(lane).toBeVisible();
    await expect
      .poll(() => panel.evaluate((e) => e.scrollWidth - e.clientWidth))
      .toBeLessThanOrEqual(1);
  }
  await file.selectOption(second);
  await expect(panel).toContainText("监听采集 · 审核快照 · 已通过");
  await expect(summary).toHaveCount(0);
  await expect(panel).not.toContainText(/采样静默未验证|补读|削顶样本对占比/);
  await expect(panel.getByRole("combobox")).toHaveCount(3);
  await round.selectOption("2");
  await expect(panel).toContainText("QI · 顺序已标定");
  await expect(panel).toContainText("本轮有 1 处缺口");
  expect(requests).toEqual([
    ["", undefined],
    [first, undefined],
    [first, "0"],
    [second, undefined],
    [second, "0"],
    [second, "1"],
  ]);
  expect(checks).toEqual([]);
  expect(errors).toEqual([]);
});

test("本机双收 H5 只核对一次站次，切换接收路不受核对延迟影响", async ({
  page,
}) => {
  const checks = [];
  let finish;
  const hold = new Promise((resolve) => {
    finish = resolve;
  });
  const { panel, file, lane, errors } = await open(
    page,
    undefined,
    async (key) => {
      checks.push(key);
      await hold;
      return {
        json: {
          status: "matched",
          matched: true,
          research_only: true,
          updates_progress: false,
          reason: "未核验实测位置或采集来源。",
          station: {
            project_name: "试验场",
            job_name: "同帧",
            task_name: "双收",
            plan_revision: 2,
            ordinal: 8,
            bs: "B0",
            receivers: [
              { role: "R1", code: "U0" },
              { role: "R2", code: "U1" },
            ],
            required: "same_event",
          },
        },
      };
    },
  );
  const region = panel.getByRole("region", { name: "站次核对" });
  await file.selectOption(first);
  await expect(region).toContainText("正在核对");
  await lane.selectOption("1");
  await expect(panel).toContainText("CRC32 22222222");
  finish();
  await expect(region).toContainText("试验场 / 同帧 / 双收 · V2 · 第 8 站");
  await expect(region).toContainText("BS B0 · R1 U0 · R2 U1");
  await expect(region).toContainText("不登记审核或更新采集进度");
  await expect(region.getByRole("button")).toHaveCount(0);
  await file.selectOption(second);
  await expect(panel).toContainText("已通过");
  await expect(region).toHaveCount(0);
  expect(checks).toEqual([first + "/station"]);
  expect(errors).toEqual([]);
});
test("站次核对不可用时双收波形仍能回放，不标为通过", async ({ page }) => {
  const { panel, file, errors } = await open(page, undefined, async () => ({
    status: 403,
    json: { error: { message: "仅本机管理员" } },
  }));
  await file.selectOption(first);
  await expect(panel).toContainText("暂时无法核对站次");
  await expect(panel).toContainText("CRC32 11111111");
  await expect(panel.getByRole("alert")).toHaveCount(0);
  expect(errors).toEqual([]);
});
test("重新打开同一双收文件时，旧的站次核对不能覆盖当前结果", async ({
  page,
}) => {
  let finish,
    lookups = 0;
  const hold = new Promise((resolve) => {
    finish = resolve;
  });
  const { panel, file, errors } = await open(page, undefined, async () => {
    const old = ++lookups === 1;
    if (old) await hold;
    return {
      json: {
        status: old ? "unlinked" : "mismatch",
        matched: false,
        reason: old ? "旧的未绑定结果" : "当前站次不一致",
        research_only: true,
        updates_progress: false,
        station: null,
      },
    };
  });
  const region = panel.getByRole("region", { name: "站次核对" });
  await file.selectOption(first);
  await expect.poll(() => lookups).toBe(1);
  await file.selectOption(second);
  await expect(region).toHaveCount(0);
  await file.selectOption(first);
  await expect(region).toContainText("当前站次不一致");
  const oldResponse = page.waitForResponse(
    "**/api/v1/iq/replay/files/*/station",
  );
  finish();
  await (await oldResponse).finished();
  await panel.getByLabel("接收路与数据段").selectOption("1");
  await expect(panel).toContainText("CRC32 22222222");
  await expect(region).toContainText("当前站次不一致");
  expect(errors).toEqual([]);
});
test("已审核的主动双收 H5 保留独立同帧结论和原始时间轴，切换研究包时清除", async ({
  page,
}) => {
  const { panel, file, lane, errors } = await open(page, (key, index, json) => {
    if (index !== undefined || !key) return;
    return {
      json: {
        ...json,
        source: "scheduled",
        purpose: key === first ? "reviewed_snapshot" : "research",
        state: key === first ? "accepted" : "pending_review",
        relative_fit_supported: key === first,
        reviews:
          key === first
            ? [
                {
                  decision: "accepted",
                  created_at: 1767225600000,
                  note: "逐路复核",
                },
              ]
            : [],
        segments:
          key === first
            ? json.segments
            : report(first).segments.map((s) => ({ ...s, events: [] })),
      },
    };
  });
  await file.selectOption(first);
  await expect(panel).toContainText("计划采集 · 审核快照 · 已通过");
  await expect(panel).toContainText("已独立核对同一目标帧");
  await expect(panel).toContainText("不能证明 ADC 同步采样");
  const target = panel.getByRole("row").filter({ hasText: "D1" });
  await expect(target).toContainText("-59.45");
  await lane.selectOption("1");
  await expect(target).toContainText("+59.45");
  await panel.getByText("审核记录（1）").click();
  await expect(panel.getByText("逐路复核", { exact: false })).toBeVisible();
  await file.selectOption(second);
  await expect(panel).toContainText("双收研究包 · 同帧和样本对齐未验证");
  await expect(panel).not.toContainText("已独立核对同一目标帧");
  await expect(target).toHaveCount(0);
  expect(errors).toEqual([]);
});
test("双收 H5 选择框区分同前缀 UUID，详情保留完整编号，局部标记诊断仅限本文件", async ({
  page,
}) => {
  const ids = [
    "01a2baf0-0071-7761-9395-20dd11112222",
    "01a2baf0-0071-7761-9395-20dd33334444",
  ];
  await page.setViewportSize({ width: 320, height: 844 });
  const { panel, file, lane, errors } = await open(page, (key, index, json) => {
    if (!key || index !== undefined) return;
    const alignment = {
      error: "MARKER_AMBIGUOUS_OR_WEAK",
      failed_marker: "V",
      confidence: 0.76123,
      threshold: 0.8,
    };
    if (key === second) return { json: { ...json, alignment } };
    return {
      json: {
        ...json,
        source: "scheduled",
        state: "pending_review",
        alignment,
        segments: json.segments.map((s, i) => ({
          ...s,
          role: "R" + (i + 1),
          segment_id: ids[i],
        })),
      },
    };
  });
  await file.selectOption(first);
  await expect(lane.locator("option")).toHaveText([
    "R1 U001 · C5 · …11112222",
    "R2 U002 · S31 · …33334444",
  ]);
  const diagnostic = panel.getByRole("region", { name: "相对拟合诊断" });
  for (const text of [
    "相对拟合未通过",
    "标记帧的相关峰不唯一或强度不足",
    "标记 V",
    "局部相关峰值 0.76123",
    "阈值 0.80",
    "不能代表整段信号质量或证明硬件同步",
  ])
    await expect(diagnostic).toContainText(text);
  await expect(panel).toContainText("已独立核对同一目标帧");
  const details = panel.getByText("样本范围与文件指纹");
  await details.click();
  await expect(panel.getByText(ids[0], { exact: true })).toBeVisible();
  await expect
    .poll(() => panel.evaluate((e) => e.scrollWidth - e.clientWidth))
    .toBeLessThanOrEqual(1);
  await lane.selectOption("1");
  await expect(panel).toContainText("CRC32 22222222");
  await details.click();
  await expect(panel.getByText(ids[1], { exact: true })).toBeVisible();
  await expect(panel).not.toContainText(ids[0]);
  await file.selectOption(second);
  await expect(panel).toContainText("CRC32 11111111");
  await expect(lane.locator("option")).toHaveText(["接收 1 · C5 · 段 1"]);
  await expect(diagnostic).toHaveCount(0);
  expect(errors).toEqual([]);
});
test("同帧回放缺少局部数值时只显示归档原因，不能推断另一标记的峰值", async ({
  page,
}) => {
  const { panel, file } = await open(page, (key, index, json) => {
    if (key !== first || index !== undefined) return;
    return {
      json: {
        ...json,
        source: "scheduled",
        alignment: { error: "MARKER_UNCONFIRMED" },
      },
    };
  });
  await file.selectOption(first);
  const diagnostic = panel.getByRole("region", { name: "相对拟合诊断" });
  await expect(diagnostic).toContainText("两路没有同时确认 A、B、V 三个标记帧");
  await expect(diagnostic).not.toContainText("局部相关峰值");
  await expect(diagnostic).not.toContainText("阈值");
});
test("手机双收回放不查询本机的站次绑定", async ({ page }) => {
  await page.route("**/api/v1/access/me", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), local: 0 },
    });
  });
  const checks = [];
  const { panel, file } = await open(page, undefined, (key) => {
    checks.push(key);
  });
  await file.selectOption(first);
  await expect(panel).toContainText("CRC32 11111111");
  await expect(panel.getByRole("region", { name: "站次核对" })).toHaveCount(0);
  expect(checks).toEqual([]);
});
test("过期的 H5 元数据与波形响应不覆盖新选择或显示旧错误", async ({ page }) => {
  let releaseReport, releaseWave;
  const holdReport = new Promise((resolve) => {
    releaseReport = resolve;
  });
  const holdWave = new Promise((resolve) => {
    releaseWave = resolve;
  });
  const { panel, file, lane, errors } = await open(page, async (key, index) => {
    if (key === second && index === undefined) {
      await holdReport;
      return { status: 409, json: { error: { message: "过期报告错误" } } };
    }
    if (key === first && index === "0") await holdWave;
  });
  const waiting = page.waitForRequest((r) =>
    r.url().endsWith(root + "/" + second),
  );
  await file.selectOption(second);
  await waiting;
  const waveRequest = page.waitForRequest((r) =>
    r.url().endsWith(root + "/" + first + "/segments/0"),
  );
  await file.selectOption(first);
  await waveRequest;
  await lane.selectOption("1");
  await expect(panel).toContainText("CRC32 22222222");
  const stale = Promise.all(
    [second, first + "/segments/0"].map((p) =>
      page.waitForResponse((r) => r.url().endsWith(root + "/" + p)),
    ),
  );
  releaseWave();
  releaseReport();
  await stale;
  await page.evaluate(
    () =>
      new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),
  );
  await expect(panel).toContainText("CRC32 22222222");
  await expect(lane).toHaveValue("1");
  await expect(panel.getByRole("alert")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("H5 读取失败清空旧波形，拒绝错误摘要或错误段，支持重试", async ({
  page,
}) => {
  let attempts = 0;
  const { panel, file, lane, errors } = await open(page, (key, index, json) => {
    if (key === second && index === undefined)
      return { json: { ...json, sha256: first } };
    if (key === first && index === "1") {
      attempts++;
      if (attempts === 1)
        return { status: 409, json: { error: { message: "文件已变化" } } };
      if (attempts === 2) return { json: { ...json, order: "QI" } };
    }
  });
  await file.selectOption(first);
  await expect(panel.locator("canvas")).toHaveCount(3);
  await lane.selectOption("1");
  const alert = panel.getByRole("alert");
  await expect(alert).toContainText("文件已变化");
  await expect(panel.locator("canvas")).toHaveCount(0);
  await alert.getByRole("button", { name: "重试" }).click();
  await expect(alert).toContainText("波形与所选数据段不匹配");
  await expect(panel.locator("canvas")).toHaveCount(0);
  await alert.getByRole("button", { name: "重试" }).click();
  await expect(panel).toContainText("CRC32 22222222");
  await file.selectOption(second);
  await expect(alert).toContainText("文件指纹或数据段不匹配");
  await expect(panel.locator("canvas")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("无 IQ H5 挂载时隐藏回放组件", async ({ page }) => {
  const { panel, requests } = await open(page, () => ({ json: { items: [] } }));
  await expect.poll(() => requests.length).toBe(1);
  await expect(page.getByLabel("IQ8 文件")).toBeVisible();
  await expect(panel).toHaveCount(0);
});

test("S31 ESR2 研究回放按实收区间切换，缺口和未知首尾不补全", async ({
  page,
}) => {
  const { panel, file, lane, requests, errors } = await open(
    page,
    (key, index) => {
      if (!key) return;
      const doc = spool(key);
      return {
        json:
          index === undefined
            ? doc
            : {
                ...wave(doc.segments[Number(index)]),
                crc32: index === "1" ? "22222222" : "11111111",
              },
      };
    },
  );
  await page.setViewportSize({ width: 320, height: 844 });
  await page.emulateMedia({ colorScheme: "dark" });
  await file.selectOption(first);
  const stream = panel.getByRole("region", { name: "S31 ESR2 长流实验" });
  await expect(stream).toContainText("仅限研究");
  await expect(stream).toContainText("合成数据");
  await expect(stream).toContainText("数据有缺口");
  await expect(stream).toContainText("未确认停机");
  await expect(stream).toContainText("已知缺失 1,344 点");
  await expect(stream).toContainText(
    "起点未知、末尾未知，未记录的范围无法推算",
  );
  await expect(stream).toContainText("当前段 0.0336–0.1008 ms");
  await expect(panel).toContainText("当前段已核对 · CRC32 11111111");
  const track = stream.getByRole("group", { name: "长流时间轴" });
  const initial = track.getByRole("button", {
    name: "实收段 1 · 0.0336–0.1008 ms",
  });
  const next = track.getByRole("button", {
    name: "实收段 2 · 0.1344–0.168 ms",
  });
  await expect(initial).toHaveAttribute("aria-pressed", "true");
  await expect(track.getByRole("img")).toHaveCount(2);
  const gap = track.getByRole("img", { name: "缺口 · 0.1008–0.1344 ms" });
  await gap.click();
  await expect(initial).toHaveAttribute("aria-pressed", "true");
  expect(
    (await initial.boundingBox()).width / (await gap.boundingBox()).width,
  ).toBeCloseTo(2, 1);
  await next.click();
  await expect(panel).toContainText("当前段已核对 · CRC32 22222222");
  await expect(stream).toContainText("当前段 0.1344–0.168 ms");
  await expect(next).toHaveAttribute("aria-pressed", "true");
  await expect(lane).toHaveValue("1");
  await expect(panel.locator("canvas")).toHaveCount(3);
  await next.press("ArrowLeft");
  await expect(initial).toBeFocused();
  await expect(panel).toContainText("当前段已核对 · CRC32 11111111");
  await expect
    .poll(() => panel.evaluate((e) => e.scrollWidth - e.clientWidth))
    .toBeLessThanOrEqual(1);
  expect(requests).toEqual([
    ["", undefined],
    [first, undefined],
    [first, "0"],
    [first, "1"],
    [first, "0"],
  ]);
  await page.emulateMedia({ colorScheme: "light" });
  await file.selectOption(second);
  await expect(stream).toContainText("数据完整");
  await expect(stream).toContainText("停机已确认");
  await expect(stream).not.toContainText("末尾未知");
  await expect(stream).not.toContainText("合成数据");
  await expect(track.getByRole("img")).toHaveCount(0);
  await expect(track.getByRole("button")).toHaveCount(1);
  expect(errors).toEqual([]);
});
