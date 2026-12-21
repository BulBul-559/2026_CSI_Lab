import { expect, test } from "@playwright/test";
import { pathLength, spatialOrder, renumber } from "../src/pointOrder.ts";

test("空间规划跨网格及高程，保留未选位置，避免重名", () => {
  const points = [
    [3, 0, 1],
    [1, 0, 1],
    [1, 0, 5],
    [2, 0, 1],
    [-1, 0, 6],
  ].map((xyz_m, i) => ({ xyz_m, code: "P00" + (i + 1) }));
  const route = spatialOrder(points.slice(0, 4));
  expect(route.map((p) => p.code)).toEqual(["P002", "P004", "P001", "P003"]);
  const changed = renumber(points, route, "N", 999);
  expect(changed.map((p) => p.code)).toEqual([
    "N999",
    "N1000",
    "N1001",
    "N1002",
    "P005",
  ]);
  expect(changed[4]).toBe(points[4]);
  expect(() => renumber(points, route, "P", 2)).toThrow(/重名/);
  expect(() => renumber(points, route, "P", 1.5)).toThrow();
  const grid = Array.from({ length: 10000 }, (_, i) => ({
    xyz_m: [i % 100, Math.floor(i / 100), 1.2],
  }));
  const ordered = spatialOrder(grid.reverse());
  expect(new Set(ordered).size).toBe(10000);
  expect(pathLength(ordered)).toBe(9999);
  // A grid with gaps must not strand the operator in its middle.
  const gaps = Array.from({ length: 40 }, (_, i) => ({
    xyz_m: [i % 8, Math.floor(i / 8), 1.2],
  })).filter((_, i) => ![1, 2, 39].includes(i));
  expect(pathLength(spatialOrder(gaps))).toBeLessThan(36.5);
});

test("规划器拾取、分栏草稿、跨页选择和空间顺序", async ({ page }, info) => {
  test.skip(
    !!process.env.LAB_TEST_CODE,
    "已启用一次性配对时由主工作流覆盖建档",
  );
  test.setTimeout(110000);
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  const button = (name) => page.getByRole("button", { name, exact: true });
  const click = (name) => button(name).click({ timeout: 9000 });
  const input = (name) => page.getByLabel(name, { exact: true });
  const rows = page.locator(".siteList .item");
  await page.goto("/");
  await click("新建项目");
  await page.getByLabel("项目名称").fill("点位规划测试");
  await page.getByPlaceholder("例如 教四 115").fill("实验室");
  await page.getByLabel("场景说明").fill("独立点位测试");
  await input("空场景").check();
  await expect(page.locator("input[type=file]")).toBeDisabled();
  await click("创建项目");
  const canvas = page.locator('.viewport[aria-busy="false"] canvas');
  await expect(canvas).toBeVisible({ timeout: 12000 });
  await click("俯视");
  const pins = page.locator(".viewport .mapLabel");
  const pick = (x, y) => canvas.click({ position: { x, y } });
  for (const mode of ["测距", "轨迹"]) {
    await click(mode);
    for (const coords of [
      [230, 200],
      [345, 245],
      [325, 325],
    ])
      await pick(...coords);
    const queue = page.getByLabel("拾取点队列").locator("li");
    await expect(queue).toHaveCount(3);
    await expect(pins).toHaveCount(3);
    const first = await queue.first().locator("small").textContent();
    await queue.first().dragTo(queue.last());
    await expect(queue.last().locator("small")).toHaveText(first);
    await click("删除第2个拾取点");
    await expect(queue).toHaveCount(2);
    await expect(pins).toHaveCount(2);
  }
  await page.screenshot({ path: info.outputPath("picks.png") });
  await click("网格");
  await pick(230, 200);
  await expect(pins).toHaveCount(1);
  for (const [coord, value] of [
    ["00", "0"],
    ["01", "0"],
    ["02", "1.2"],
    ["10", "7"],
    ["11", "4"],
  ]) {
    await input("坐标" + coord).fill(value);
  }
  await click("预览UE 终端点列");
  await expect(button("预览 40")).toBeVisible();
  await expect(rows).toHaveCount(30);
  await rows.first().locator("button").click();
  await input("预览点Z").fill("1.5");
  await expect(page.locator(".siteList .on")).toContainText("1.50");
  await click("BS 基站点");
  await expect(rows).toHaveCount(0);
  await click("单点");
  await pick(311, 212);
  await expect(pins).toHaveCount(1);
  await click("预览BS 基站点列");
  await expect(rows).toHaveCount(1);
  await click("UE 终端点");
  await expect(rows).toHaveCount(30);
  await expect(input("预览点Z")).toHaveValue("1.5");
  await input("全选当前页").check();
  await expect(page.getByText("已选 30 / 40")).toBeVisible();
  await click("下一页");
  await input("全选所有节点").check();
  await expect(page.getByText("已选 40 / 40")).toBeVisible();
  await click("取消选择");
  await input("选择点位 U040").check();
  await click("上一页");
  await input("选择点位 U002").check();
  await click("删除所选");
  await click("确认删除");
  await expect(button("预览 38")).toBeVisible();
  await input("选择点位 U001").check();
  await input("选择点位 U003").check();
  await click("重新编号");
  await input("编号前缀").fill("Q");
  await input("起始编号").fill("77");
  await click("确认重新编号");
  await expect(rows.first()).toContainText("Q077");
  await expect(rows.nth(1)).toContainText("Q078");
  await expect(rows.nth(2)).toContainText("U004");
  await click("保存 38 个 UE 终端点");
  await expect(button("已保存 38")).toBeVisible();
  await click("BS 基站点");
  await click("保存 1 个 BS 基站点");
  await expect(button("已保存 1")).toBeVisible();
  await click("UE 终端点");
  await rows.first().locator("button").click();
  await click("修改");
  await input("修改点Z").fill("1.2");
  await input("点名").fill("Origin");
  await click("保存修改");
  await expect(rows.first()).toContainText("Origin");
  await input("选择点位 Q078").check();
  await click("删除所选");
  await click("确认删除");
  await expect(button("已保存 37")).toBeVisible();
  await input("全选所有节点").check();
  await page.screenshot({ path: info.outputPath("selection.png") });
  await click("重新编号");
  await expect(input("起始编号")).toHaveValue("1");
  await input("编号前缀").fill("S");
  await click("确认重新编号");
  await expect(rows.first()).toContainText("S001");
  await expect(input("显示UE 终端点顺序")).toBeChecked();
  await expect(page.getByText("起 · S001")).toBeVisible();
  await page.screenshot({ path: info.outputPath("ordered.png") });
  await page.reload();
  await expect(button("已保存 37")).toBeVisible();
  await expect(rows.first()).toContainText("S001");
  await expect(rows.first()).toContainText("0.00 / 0.00 / 1.20");
  // U002 and U003 were removed, so the nearest surviving point is (0, 1, 1.2).
  await expect(rows.nth(1)).toContainText("0.00 / 1.00 / 1.20");
  await click("下一页");
  await expect(rows.last()).toContainText("S037");
  await click("BS 基站点");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("B001");
  await click("单点");
  await input("单点X").fill("3.14");
  await click("预览BS 基站点列");
  await expect(rows.first()).toContainText("B002");
  await click("采集计划");
  await expect(page.getByRole("alert")).toContainText("未保存");
  await page.getByRole("button", { name: "关闭提示" }).click();
  await click("保存 1 个 BS 基站点");
  await expect(button("已保存 2")).toBeVisible();
  await click("采集计划");
  await click("锁定并进入采集计划");
  const tx2 = page.locator(".planning").getByRole("checkbox", { name: /B002/ });
  await expect(tx2).toBeChecked();
  await tx2.uncheck();
  await expect(page.locator(".txMap")).toContainText("1 / 2");
  await click("保存任务组并规划站次");
  await expect(page.locator(".planning textarea").first()).toHaveValue(
    /^S002\nS003\n([\s\S]*)S037$/,
  );
  await click("预检所选任务");
  await click("生成 1 个任务草稿");
  await expect(page.locator(".planning .visit").first()).toContainText(
    "B · S002",
  );
  await click("点位规划");
  await expect(page.getByText(/点位已锁定/)).toBeVisible();
  await expect(rows.first()).toContainText("S001");
  await expect(
    rows.first().locator("svg[aria-label='已用于计划']"),
  ).toBeVisible();
  await rows.first().locator("button").click();
  await expect(button("修改")).toHaveCount(0);
  await expect(button("网格")).toHaveCount(0);
  await click("BS 基站点");
  await expect(rows.last()).toContainText("B002");
  expect(errors).toEqual([]);
});

import { movement, origin } from "../src/movement.ts";
test("位移依据物理设备和实测起点，保留双轴和旋转提示", () => {
  const p = {
    role: "A",
    code: "R01",
    device_id: "c5",
    physical_id: "one",
    xyz_m: [0, 1, 2],
    orientation: { x: [0, 1, 0] },
  };
  const start = origin("station1", "plan", 1, [p], { A: [1.0049, 1, 2] });
  const dest = {
    ...p,
    role: "B",
    xyz_m: [2.0051, 0, 1],
    orientation: { x: [1, 0, 0] },
  };
  const [m] = movement([dest], start);
  expect(m.text).toBe("向北 1.00 m · 向西 1.00 m");
  expect(m.note).toContain("降低 1.00 m · 朝向有变");
  expect(
    movement([{ ...dest, physical_id: "changed" }], start)[0].before,
  ).toBeUndefined();
  expect(
    movement([{ ...dest, xyz_m: [1.0049, 1, 2], orientation: null }], start)[0]
      .note,
  ).toContain("请核对朝向");
});
