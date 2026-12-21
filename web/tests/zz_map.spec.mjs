import { test, expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

test("3D map follows the current job, visit order and selected station", async ({
  page,
}, info) => {
  // The authentication workflow consumes the one-time code in its own test.
  test.skip(!!process.env.LAB_TEST_CODE, "Uses the disposable open-access Hub");
  test.setTimeout(90000);
  const failures = [];
  page.on("pageerror", (e) => failures.push(e.message));
  const post = async (path, data, version) => {
    const response = await page.request.post("/api/v1/" + path, {
      data,
      headers: {
        "Idempotency-Key": randomUUID(),
        ...(version && { "If-Match": JSON.stringify(String(version)) }),
      },
    });
    expect(response.ok(), await response.text()).toBeTruthy();
    return response.json();
  };
  const name = "站次地图-" + randomUUID().slice(0, 8);
  const project = await post("projects", {
    name,
    place: "地图自检",
    owner: "仿真",
  });
  const asset = await page.request.post("/api/v1/assets", {
    headers: { "Idempotency-Key": randomUUID() },
    multipart: {
      file: {
        name: "room.stl",
        mimeType: "application/octet-stream",
        buffer: Buffer.from(
          "solid floor\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 6 0 0\nvertex 0 12 0\nendloop\nendfacet\nendsolid floor\n",
        ),
      },
    },
  });
  expect(asset.ok()).toBeTruthy();
  const scene = await post(
    "projects/" + project.project_id + "/scenes",
    {
      description: "地图测试",
      frame: {
        origin: "西南角",
        axis_directions: ["north", "east", "up"],
        handedness: "left",
        ground_z_m: 0,
        reference: "底座",
      },
      model_asset_id: (await asset.json()).asset_id,
      registration: {
        source_unit: "m",
        up_axis: "Z",
        model_to_project: [
          [1, 0, 0, 0],
          [0, 1, 0, 0],
          [0, 0, 1, 0],
          [0, 0, 0, 1],
        ],
      },
    },
    project.version,
  );
  const job = await post("scenes/" + scene.scene_version_id + "/layouts", {
    name: "地图流程",
  });
  const base = "jobs/" + job.job_id + "/";
  const position = (code, x, y) => ({
    code,
    xyz_m: [x, y, 1],
    reference: "天线中心",
  });
  await post(base + "tx-sites", { items: [position("Tx1", 4, 4)] });
  const sites = Array.from({ length: 33 }, (_, i) =>
    position("Rx" + (998 + i), 1 + Math.floor(i / 10), 1 + (i % 10)),
  );
  await post(base + "locations", { items: sites });
  await page.goto("/");
  await page.locator(".project").filter({ hasText: name }).click();
  const pick = (text) =>
    page.getByRole("button", { name: text, exact: true }).click();
  await expect(page.locator(".siteList .item").first()).toBeVisible();
  await pick("采集计划");
  await pick("锁定并进入采集计划");
  await expect(
    page.locator(".txMap .viewport[aria-busy=false] canvas"),
  ).toBeVisible();
  await pick("保存任务组并规划站次");
  await expect(page.locator(".matrixMap canvas")).toBeVisible();
  await expect(page.locator(".planning textarea").first()).toHaveValue(
    sites
      .slice(1)
      .map((s) => s.code)
      .join("\n"),
  );
  await pick("预检所选任务");
  await pick("生成 1 个任务草稿");
  const map = page.locator(".stationMap");
  const stationTwo = page.getByRole("button", { name: "#2", exact: true });
  // Hold the response while the draft map is still visible. A selection
  // made on that instance would disappear when the new task version mounts.
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  await page.route("**/publish-plan", async (route) => {
    const response = await route.fetch();
    await gate;
    await route.fulfill({ response });
  });
  try {
    await pick("发布此计划");
    await expect(map.locator(".viewport")).toContainText("UE B · Rx999");
    await expect(stationTwo).toBeDisabled();
    await expect(map.getByTitle("查看后一站")).toBeDisabled();
  } finally {
    release();
  }
  await expect(
    page.getByRole("button", { name: "开始现场采集", exact: true }),
  ).toBeEnabled();
  await expect(map.locator(".viewport[aria-busy=false] canvas")).toBeVisible();
  await expect(map.locator(".hint")).toHaveCount(0);
  await expect(map.locator(".viewport")).toContainText("UE B · Rx999");
  await stationTwo.click();
  await expect(map.locator(".viewport")).toContainText("UE B · Rx1000");
  await map.getByRole("button", { name: "俯视" }).click();
  const target = await map
    .locator(".mapLabel")
    .filter({ hasText: "Rx1000" })
    .evaluate((el) => ({
      x: parseFloat(el.style.left),
      y: parseFloat(el.style.top),
    }));
  await map.getByTitle("查看后一站").click();
  await expect(page.locator(".visit.focused")).toContainText("Rx1001");
  await map.locator("canvas").click({ position: target });
  const row = page.locator(".visit.focused");
  await expect(row).toContainText("Rx1000");
  await row.getByRole("button", { name: "跳过" }).click();
  await row.getByPlaceholder("填写原因").fill("测试进度同步");
  await row.getByRole("button", { name: "确认" }).click();
  await expect(map.locator(".summary")).toContainText("#2 · 已跳过");
  await map.getByLabel("移动路线").check();
  await map.screenshot({ path: info.outputPath("station-map.png") });
  await pick("#30");
  await map.getByTitle("查看后一站").click();
  await expect(page.locator(".visit.focused")).toContainText("Rx1029");
  await page.locator(".visit.focused").getByText("进入采集").click();
  await expect(map.locator(".summary")).toContainText("#31 · 未采样");
  await page.getByText("实测位置与备注", { exact: true }).click();
  await page.getByLabel("B 实测位置").fill("2 3 1");
  await expect(
    map.locator(".mapLabel").filter({ hasText: "B · 实测" }),
  ).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await map.getByTitle("查看前一站").click();
  await expect(map.locator(".summary")).toContainText("#30 · 未采样");
  await map.getByText("前往第 30 站").click();
  await expect(page.getByText("第 30 站", { exact: true })).toBeVisible();
  await expect(
    map.locator(".mapLabel").filter({ hasText: "Rx1028" }),
  ).toBeVisible();
  await map.screenshot({ path: info.outputPath("capture-map.png") });
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  expect(failures).toEqual([]);
});
