import { test, expect } from "@playwright/test";
import { checkLabel, metric, stableGroup } from "../src/stability.ts";
import { publish } from "./field-fixture.mjs";

function report(role, status = "stable") {
  return {
    role,
    item_id: role,
    metrics: {
      count: 100,
      end: { end_reason: "complete", crc_errors: 0, drops: 0 },
      correlation: { p05: 0.998 },
      stability: {
        algorithm: "static-1",
        status,
        count: 100,
        missing: 0,
        reasons: status === "stable" ? [] : ["幅度突变"],
        bad_packets: 3,
        jumps: 2,
      },
    },
  };
}

test("只推荐整组完整的合格窗口，提醒保留通过依据，警戒不预填", () => {
  const a = report("A");
  expect(stableGroup([a], 100)).toBe(true);
  expect(stableGroup([a, report("B")], 100)).toBe(true);
  expect(stableGroup([a, a], 100)).toBe(false);
  expect(stableGroup([a], 101)).toBe(false);
  const reminder = report("B", "review");
  expect(metric(reminder)).toContain("提醒");
  expect(stableGroup([a, reminder], 100)).toBe(false);
  const alert = report("B", "retake");
  expect(metric(alert)).toBe("");
  expect(checkLabel([a, alert])).toContain("B 路 幅度突变");
  expect(stableGroup([a, alert], 100)).toBe(false);
  for (const fields of [
    { first: 2, last: 101 },
    { end: { ...a.metrics.end, crc_errors: 1 } },
    { end: { ...a.metrics.end, drops: 1 } },
    { end: null },
    { reason: "零能量" },
    { stability: { ...a.metrics.stability, missing: 1 } },
  ]) {
    const b = report("B");
    Object.assign(b.metrics, fields);
    expect(stableGroup([a, b], 100)).toBe(false);
  }
  delete a.metrics.stability;
  expect(metric(a)).toContain("P05 0.9980");
  expect(checkLabel([a])).toContain("旧报告");
  expect(stableGroup([a], 100)).toBe(false);
});

test("手机警戒可直接确认拒收，手动改判通过不携带自动拒收批注", async ({
  page,
}) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(60000);
  await page.setViewportSize({ width: 390, height: 844 });
  const { stops } = await publish(page, 1, false, 0);
  const decisions = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().endsWith("/reviews"))
      decisions.push(r.postDataJSON());
  });
  await page.route("**/api/v1/packages/*/quality", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    for (const { role, metrics } of json.items) {
      const bad = role === "B";
      metrics.stability = {
        ...report(role, bad ? "retake" : "stable").metrics.stability,
        checks: [{ label: "孤立异常", value: "3 包", status: "review" }],
        examples: bad ? [3, 5, 6] : [],
        worst: bad
          ? { packet: 3, seq: 18, k: -25, delta_db: 0.1, phase_deg: 73 }
          : null,
      };
    }
    await route.fulfill({ response, json });
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  await page.goto("/#station/" + stops[0].station_id);
  await button("连接任务设备").click();
  await page.getByRole("button", { name: "现场环境已就绪" }).click();
  await button("开始录制").click();
  await expect(button("整组拒收")).toBeEnabled({ timeout: 25000 });
  await expect(button("整组通过")).toBeDisabled();
  await expect(page.getByLabel("拒收批注")).toHaveValue(/B 路 幅度突变/);
  await button("查看报告").click();
  await expect(page.getByText(/发射序号 #18/)).toContainText("73.00°");
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  expect(decisions).toEqual([]);
  page.once("dialog", (d) => d.accept());
  await button("整组拒收").click();
  await button("修订审核").click();
  expect(decisions[0].decision).toBe("rejected");
  expect(decisions[0].reason).toContain("幅度突变");
  expect(Object.values(decisions[0].evidence)).toHaveLength(2);
  for (const role of ["A", "B"]) {
    const input = page.getByPlaceholder(role + " 路判断依据");
    await expect(input).toHaveValue("");
    await input.fill("核对" + role);
  }
  await page.getByPlaceholder("修订为通过的原因").fill("人工核实");
  await button("整组通过").click();
  await expect(button("修订审核")).toBeVisible();
  expect(decisions[1].decision).toBe("accepted");
  expect(decisions[1].reason).toBe("人工核实");
  expect(Object.values(decisions[1].evidence).sort()).toEqual([
    "核对A",
    "核对B",
  ]);
  await button("停止会话").click();
});
