import { test, expect } from "@playwright/test";
import { publish } from "./field-fixture.mjs";

const button = (page, name) => page.getByRole("button", { name, exact: true });
const flag = (page, label) => page.getByLabel(label, { exact: true });
const pulses = (page) =>
  page.evaluate(() => window.testVibrations.filter(Boolean));

test.beforeEach(async ({ page }) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(55000);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => {
    window.testVibrations = [];
    Object.defineProperty(navigator, "vibrate", {
      configurable: true,
      value(pattern) {
        window.testVibrations.push(pattern);
        return true;
      },
    });
  });
});

async function enableTransferOnly(page) {
  await button(page, "现场设置").click();
  await flag(page, "振动").check();
  for (const event of ["静置结束", "录制开始", "录制完成", "本站全部配置通过"])
    await flag(page, event).uncheck();
  await expect(flag(page, "回传完成")).toBeChecked();
  await button(page, "现场设置").click();
}

// The real simulated Hub seals a Package before the next browser snapshot.
// Hold only the browser's polls, never modify a recording or its status.
for (const { joint, offline } of [
  { joint: false, offline: false },
  { joint: true, offline: false },
  { joint: true, offline: true },
]) {
  test(
    offline
      ? "联合队列断网后恢复可审核，不补播离线期间的回传提示"
      : (joint ? "联合队列" : "单任务") + "跨过回传阶段仍提示一次，重载不补播",
    async ({ page }) => {
      const { queue, stops } = await publish(page, 1, false, 0);
      const key = joint ? (await queue()).queue_id : stops[0].station_id;
      const path = joint ? "/queues/" + key : "/stations/" + key;
      const url = "/api/v1" + path;
      const route = joint ? "queue" : "station";
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      if (joint) {
        await page.addInitScript(() => {
          window.AudioContext = class {
            state = "running";
            async resume() {}
            async close() {}
            createOscillator() {
              throw new Error("音频输出已不可用");
            }
          };
        });
      }
      await page.goto("/#" + route + "/" + key);
      await enableTransferOnly(page);
      if (joint) {
        await button(page, "现场设置").click();
        await flag(page, "声音").check();
        await expect(page.getByLabel("现场提醒设置")).toContainText(
          "声音已启用",
        );
        await button(page, "核验本站设备").click();
        await page.getByRole("button", { name: "现场环境已就绪" }).click();
      } else {
        await button(page, "连接任务设备").click();
        await page.getByRole("button", { name: "现场环境已就绪" }).click();
      }

      let release;
      const gate = new Promise((resolve) => {
        release = resolve;
      });
      await page.route(
        joint ? "**" + url + "/status" : "**/api/v1/snapshot",
        async (request) => {
          await gate;
          await request.continue();
        },
      );
      try {
        await button(page, joint ? "确认并开始本站" : "开始录制").click();
        if (offline) {
          await expect(button(page, "暂停交接")).toBeVisible();
          await page.evaluate(() => window.dispatchEvent(new Event("offline")));
        }
        await expect
          .poll(
            async () => {
              const res = await page.request.get(
                joint ? url : url + "/history?limit=1",
              );
              const data = await res.json();
              return joint ? data.state : data.items[0]?.state;
            },
            { timeout: 15000 },
          )
          .toBe(joint ? "review" : "completed");
        if (offline)
          await page.evaluate(() => window.dispatchEvent(new Event("online")));
      } finally {
        release();
      }
      await expect(button(page, "整组通过")).toBeEnabled({ timeout: 12000 });
      const notices = await pulses(page);
      const message = await page.locator(".fieldSettings").textContent();
      await button(page, "整组通过").click();
      if (joint) {
        await expect(page.locator(".console")).toContainText("1 / 1 组通过");
      } else {
        await expect(button(page, "整组通过")).toHaveCount(0);
        await button(page, "停止会话").click();
        await expect(button(page, "连接任务设备")).toBeVisible();
      }
      expect(notices).toEqual(offline ? [] : [80]);
      if (offline) expect(message).not.toContain("最近提示 · 回传完成");
      else {
        expect(message).toContain("最近提示 · 回传完成");
        if (joint) expect(message).toContain("声音不可用");
      }
      expect(errors).toEqual([]);
      expect(await pulses(page)).toEqual(notices);
      await page.reload();
      await expect(page.locator(".fieldSettings")).toBeVisible();
      await expect(page.locator(".fieldSettings")).not.toContainText(
        "最近提示",
      );
      expect(await pulses(page)).toEqual([]);
    },
  );
}

test("联合队列旧续租晚于审核和新授权返回，不误报也不掩盖本轮故障", async ({
  page,
}) => {
  const { queue } = await publish(page, 2, false, 0);
  const { queue_id } = await queue();
  const root = "**/api/v1/queues/" + queue_id;
  const approve = button(page, "整组通过");
  const start = async () => {
    await button(page, "核验本站设备").click();
    await page.getByRole("button", { name: "现场环境已就绪" }).click();
    await button(page, "确认并开始本站").click();
    await expect(approve).toBeEnabled({ timeout: 12000 });
  };
  await page.goto("/#queue/" + queue_id);
  await enableTransferOnly(page);
  await button(page, "现场设置").click();
  await flag(page, "回传完成").uncheck();
  await button(page, "现场设置").click();
  await start();

  // Deliver a real first-visit lease to the simulated Hub only when the same
  // terminal owns the next visit. The old request must be rejected by the Hub.
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const lease = root + "/lease";
  await page.route(
    lease,
    async (route) => {
      await gate;
      await route.continue();
    },
    { times: 1 },
  );
  const late = await page.waitForRequest(lease);
  try {
    await approve.click();
    await expect(page.locator(".console")).toContainText("1 / 2 组通过");
    await start();
  } finally {
    release();
  }
  const rejected = await late.response();
  expect(rejected.status()).toBe(409);
  expect((await rejected.json()).error.code).toBe("LEASE_LOST");
  await page.waitForResponse(root + "/status");
  expect(await pulses(page)).toEqual([]);
  await expect(page.locator(".console")).not.toContainText("状态更新中断");

  // A request for the current lease failing is still actionable.
  await page.route(lease, (route) => route.abort(), { times: 1 });
  await expect
    .poll(() => pulses(page), { timeout: 8000 })
    .toEqual([[80, 50, 80]]);
  await expect(approve).toBeEnabled();
  await approve.click();
  await expect(page.locator(".console")).toContainText("2 / 2 组通过");
});

for (const joint of [false, true]) {
  test(
    (joint ? "联合队列" : "单任务") + "静置时主动取消不触发设备异常或回传完成",
    async ({ page }) => {
      const { stops, queue } = await publish(page, 1, false, 12000);
      await page.goto(
        joint
          ? "/#queue/" + (await queue()).queue_id
          : "/#station/" + stops[0].station_id,
      );
      await enableTransferOnly(page);
      if (joint) {
        await button(page, "核验本站设备").click();
        await page.getByRole("button", { name: "现场环境已就绪" }).click();
        await button(page, "确认并开始本站").click();
      } else {
        await button(page, "连接任务设备").click();
        await page.getByRole("button", { name: "现场环境已就绪" }).click();
        await button(page, "开始录制").click();
      }
      await page.getByText("取消本次", { exact: true }).click();
      await page.getByPlaceholder("取消原因").fill("重新摆放");
      page.once("dialog", (d) => d.accept());
      await button(page, "取消录制").click();
      await expect(page.getByLabel("录制状态")).toHaveCount(0);
      if (joint) {
        await expect(button(page, "暂停交接")).toHaveCount(0, {
          timeout: 12000,
        });
        await expect(page.locator(".console")).toContainText("重新摆放");
      } else {
        await expect(page.locator(".stationPanel")).toContainText("已取消");
        await expect(page.locator(".stationPanel")).not.toContainText(
          "设备或采集异常",
        );
        await button(page, "停止会话").click();
        await expect(button(page, "连接任务设备")).toBeVisible();
      }
      expect(await pulses(page)).toEqual([]);
      await expect(page.locator(".fieldSettings")).not.toContainText(
        "最近提示",
      );
    },
  );
}

test("常亮授权与系统回收、延迟授权和受限振动相互独立", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  const { stops } = await publish(page, 1);
  await page.addInitScript(() => {
    window.locks = [];
    Object.defineProperty(navigator, "wakeLock", {
      value: {
        async request(kind) {
          const lock = new EventTarget();
          lock.released = false;
          lock.release = async () => {
            if (lock.released) return;
            lock.released = true;
            lock.dispatchEvent(new Event("release"));
          };
          window.locks.push(lock);
          if (window.delayGrant)
            await new Promise((resolve) => {
              window.finishGrant = resolve;
            });
          return lock;
        },
      },
    });
    window.testHidden = (hidden) => {
      Object.defineProperty(document, "hidden", {
        configurable: true,
        value: hidden,
      });
      document.dispatchEvent(new Event("visibilitychange"));
    };
  });
  await page.goto("/#station/" + stops[0].station_id);
  await button(page, "现场设置").click();
  const power = flag(page, "屏幕常亮");
  const note = page.getByLabel("现场提醒设置");
  const locks = () => page.evaluate(() => window.locks.map((l) => l.released));
  await power.check();
  await expect(note).toContainText("常亮已开启");
  await flag(page, "振动").check();
  await page.evaluate(() => {
    Object.defineProperty(navigator, "vibrate", {
      value() {
        throw new Error("策略禁用振动");
      },
    });
    window.testHidden(true);
  });
  await expect.poll(locks).toEqual([true]);
  await page.evaluate(() => window.testHidden(false));
  await expect(note).toContainText("常亮已开启");
  await page.evaluate(() => window.locks[1].release());
  await expect(note).toContainText("系统已释放常亮");
  await page.evaluate(() => (window.delayGrant = true));
  await button(page, "申请常亮").click();
  await expect.poll(locks).toEqual([true, true, false]);
  await power.uncheck();
  await page.evaluate(() => window.finishGrant());
  await expect.poll(locks).toEqual([true, true, true]);
  await expect(note).not.toContainText("常亮已开启");
  await flag(page, "振动").uncheck();
  await page.evaluate(() => (window.delayGrant = false));
  await power.check();
  await expect(note).toContainText("常亮已开启");
  await page.goto("/#overview");
  await expect.poll(locks).toEqual([true, true, true, true]);
  await page.goto("/#station/" + stops[0].station_id);
  await button(page, "现场设置").click();
  await expect(note).toContainText("请手动申请本次常亮");
  expect(await locks()).toHaveLength(4);
  expect(errors).toEqual([]);
});
