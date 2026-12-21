import { expect, test } from "@playwright/test";
import { existsSync } from "node:fs";
test("PC-A 项目、场景与点位", async ({ page }, info) => {
  test.setTimeout(100000);
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("response", (res) => {
    if (res.status() >= 400 && !res.url().endsWith("/access/me"))
      console.log(res.status(), res.url());
  });
  const click = (name) =>
    page.getByRole("button", { name, exact: true }).click({ timeout: 6000 });
  await page.goto("/");
  if (process.env.LAB_TEST_CODE) {
    await page.locator("input[type=password]").fill(process.env.LAB_TEST_CODE);
    await click("进入工作台");
    await click("个人");
    await page.getByLabel("配对类型").selectOption("node");
    await page.getByLabel("配对名称").fill("PC-A");
    await click("生成一次性配对码");
    await expect(page.locator("code")).toHaveText(/^[a-zA-Z0-9_-]{24}$/);
  } else {
    await expect(page.getByRole("button", { name: "新建项目" })).toBeVisible();
    await expect(page.locator("input[type=password]")).toHaveCount(0);
    await page.context().clearCookies();
    await page.reload();
    await click("个人");
    await expect(page.getByText(/浏览器和采集节点自动接入/)).toBeVisible();
    await expect(page.getByLabel("配对类型")).toHaveCount(0);
  }
  await page.locator(".dialog .row button").first().click();
  await expect(page.locator("code")).toHaveCount(0);
  await click("管理");
  await expect(page.locator(".boards h3")).toHaveCount(3);
  await expect(page.locator(".nodes")).toContainText("模拟节点");
  await expect(page.locator(".people")).toContainText("个人");
  await expect(page.locator(".boards")).toContainText("RJ45 直连");
  await click("核验无线缓存");
  await expect(page.getByText(/应答正常，已结束检测/)).toBeVisible({
    timeout: 12000,
  });
  await expect(page.locator(".boards")).toContainText(
    "无线缓存目标上限 1024 包",
  );
  await expect(page.locator(".boards")).toContainText(
    "板端容量 1228 包（含冗余空间）",
  );
  await page.screenshot({ path: info.outputPath("devices.png") });
  await click("观测");
  await page
    .locator("label")
    .filter({ hasText: "接收" })
    .locator("select")
    .selectOption("0");
  await click("开始观测");
  const wave = page.frameLocator('iframe[title="CSI 波形"]');
  await expect(wave.locator(".stats").first()).toContainText("-43 dBm", {
    timeout: 9000,
  });
  await click("暂停显示");
  await click("继续显示");
  await click("停止会话");
  await expect(page.getByText("设备已停发")).toBeVisible();
  await click("返回");
  await click("新建项目");
  await page.getByLabel("项目名称").fill("静态信道测试");
  await page.getByPlaceholder("例如 教四 115").fill("教四 115");
  await page.getByLabel("场景说明").fill("空房，门窗关闭");
  const model = "../rooms/room01/CSI_Lab_Room_01.glb",
    file = page.locator("input[type=file]");
  if (existsSync(model)) await file.setInputFiles(model);
  else {
    await file.setInputFiles({
      name: "room.stl",
      mimeType: "application/octet-stream",
      buffer: Buffer.from(
        "solid floor\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 6.4 0 0\nvertex 0 12.3 0\nendloop\nendfacet\nendsolid floor\n",
      ),
    });
    await page.getByLabel("模型单位").selectOption("m");
  }
  await expect(page.getByText("方向核验依据")).toHaveCount(0);
  await expect(page.getByText("两段已核对的长度 (m)")).toHaveCount(0);
  await click("创建项目");
  const canvas = page.locator('.viewport[aria-busy="false"] canvas');
  await expect(canvas).toBeVisible();
  await expect(page.locator(".viewport .hint")).toHaveCount(0);
  await page.getByLabel("坐标22").fill("");
  await click("预览UE 终端点列");
  await page.getByText("U001", { exact: true }).click();
  await page.getByLabel("预览点Z").fill("1.5");
  await expect(page.locator(".siteList .on")).toContainText("1.50");
  await click("保存 12 个 UE 终端点");
  await expect(page.getByText("已保存 12")).toBeVisible();
  await click("BS 基站点");
  await click("单点");
  await click("俯视");
  await canvas.click();
  await expect(page.getByLabel("单点X")).not.toHaveValue("0");
  await click("预览BS 基站点列");
  await click("保存 1 个 BS 基站点");
  await expect(page.getByText("已保存 1", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("已保存 12", { exact: true })).toBeVisible();
  await expect(canvas).toBeVisible();
  await expect(
    page.locator(".siteList").getByRole("button").filter({ hasText: "U001" }),
  ).toContainText("1.50");
  await page.screenshot({ path: info.outputPath("room.png") });
  await click("采集计划");
  await click("锁定并进入采集计划");
  await page.getByLabel("任务组名称").fill("双机固定参考");
  await expect(
    page.getByRole("combobox", { name: /发射控制|回传/ }),
  ).toHaveCount(0);
  await click("保存任务组并规划站次");
  const goal = page.getByLabel("每站有效包数");
  await expect(goal).toHaveAttribute("max", "5000");
  await goal.fill("1025");
  await expect(page.getByText(/此任务需要有线接收/)).toBeVisible();
  await goal.fill("1024");
  await click("预检所选任务");
  await expect(page.getByText(/11 站 · 22 条接收记录/)).toBeVisible();
  await click("修改采集配置");
  await click("保存任务组并规划站次");
  await expect(goal).toHaveAttribute("max", "5000");
  await page.getByLabel("每站有效包数").fill("100");
  await click("预检所选任务");
  await expect(page.getByText(/11 站 · 22 条接收记录/)).toBeVisible();
  await click("生成 1 个任务草稿");
  await click("发布此计划");
  await expect(page.getByText(/未到访 11/)).toBeVisible();
  await page.getByRole("button", { name: "跳过", exact: true }).first().click();
  await page.getByPlaceholder("填写原因").fill("临时遮挡");
  await click("确认");
  await expect(page.getByText(/未到访.*跳过 1/)).toBeVisible();
  await click("恢复");
  await page.getByPlaceholder("填写原因").fill("恢复");
  await click("确认");
  await expect(page.getByText(/未到访.*跳过 0/)).toBeVisible();
  await click("反转站次顺序");
  await page.getByLabel("变更原因").fill("反向复查");
  await click("创建逆序草稿");
  await click("发布此计划");
  await expect(
    page.getByLabel("计划版本").locator("option:checked"),
  ).toContainText(/V2.*执行中版本/);
  const first = page.locator(".planning .lined").first();
  await expect(first).toContainText("U012");
  await page.screenshot({ path: info.outputPath("plan.png") });
  await page.getByLabel("计划版本").selectOption({ index: 1 });
  await expect(first).toContainText("U002");
  await expect(
    page.getByRole("button", { name: "跳过", exact: true }),
  ).toHaveCount(0);
  await page.getByLabel("计划版本").selectOption({ index: 0 });
  await expect(first).toContainText("U012");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  await first.getByText("进入采集").click();
  await expect(
    page.getByRole("checkbox", { name: /本次按现场接法连接/ }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "连接任务设备" }),
  ).toBeEnabled();
  await click("连接任务设备");
  const confirm = page.getByRole("button", { name: "现场环境已就绪" });
  await click("现场设置");
  await page.getByLabel("通过后切站").uncheck();
  await click("现场设置");
  await confirm.click();
  await click("开始录制");
  await expect(page.getByText("整组通过")).toBeVisible({ timeout: 20000 });
  await page.reload();
  await expect(page.getByText("待复核", { exact: true })).toBeVisible();
  const counts = page.getByRole("group", { name: "录制包数" });
  await expect(counts).toContainText("目标 100 对");
  await expect(counts).toContainText("已配对 100 对");
  await expect(counts).toContainText("正式选取 100 对");
  await expect(counts).toContainText("冗余 0 对");
  await expect(page.locator(".receipt")).toHaveCount(2);
  await expect(page.locator(".receipt").first()).toContainText("未配对 0 包");
  await expect(page.locator(".waves .tools")).toContainText(
    "正式窗口 · 100 / 100 对",
  );
  await expect(wave.locator("#common")).toHaveText("100 对");
  await wave.locator("#mode").selectOption("pdp");
  await expect(wave.locator("#pdpLegend")).toContainText("100 包");
  await page.screenshot({
    path: info.outputPath("mobile.png"),
    fullPage: true,
  });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  async function evidence() {
    for (const r of ["A", "B"])
      await page.getByPlaceholder(r + " 路判断依据").fill("信号核对");
  }
  await evidence();
  await page.getByPlaceholder("拒收或修订原因").fill("复采演示");
  page.once("dialog", (d) => d.accept());
  await click("整组拒收");
  await page.setViewportSize({ width: 1440, height: 900 });
  await confirm.click();
  await click("原站复采");
  await expect(page.getByText("待复核", { exact: true })).toBeVisible({
    timeout: 18000,
  });
  await evidence();
  await click("整组通过");
  await expect(page.getByText("已通过", { exact: true })).toBeVisible();
  await click("质检详情");
  await expect(page.getByText("原始频响稳定性")).toBeVisible();
  await page.getByText(/复算质检与现场标注/).click();
  await page.getByLabel("参考包", { exact: true }).fill("23");
  await click("重新质检");
  await expect(page.getByText(/参考 #23/)).toHaveCount(2);
  await page.getByLabel("现场说明").fill("现场复核完毕");
  await click("追加标注");
  await expect(page.getByText(/现场复核完毕/)).toBeVisible();
  await page.getByText("后处理预览 · 对照原始频响").click();
  await page.getByLabel("包序位").fill("25");
  await page.getByLabel("模板补偿").check();
  await click("计算对照");
  await expect(page.getByText(/发射序号 #24/)).toBeVisible();
  await expect(page.locator(".profiles .response")).toHaveCount(2);
  await expect(wave.locator("#common")).toHaveText("100 对");
  await page.screenshot({
    path: info.outputPath("capture.png"),
    fullPage: true,
  });
  await click("停止会话");
  await expect(page.getByText("设备已停发")).toBeVisible();
  await page.getByRole("button", { name: "下一站", exact: true }).click();
  await expect(page.getByText("第 2 站")).toBeVisible();
  await click("返回");
  await click("数据集");
  await page.getByLabel("数据集名称").fill("测量集");
  await page.locator(".plans input").first().check();
  await click("保存并选样");
  await expect(page.getByText("已拒收", { exact: true })).toBeVisible();
  await click("预览选择");
  await expect(page.getByText(/选中 1 组/)).toBeVisible();
  await click("确认选择");
  await expect(page.getByText(/缺 10 站/)).toBeVisible();
  await page.getByText("核对来源和缺口").click();
  await click("对照频响");
  await expect(page.locator(".response")).toHaveCount(1);
  await page.getByText("核对来源和缺口").click();
  await click("验证源数据");
  await page.getByLabel("部分发布原因").fill("首站抽查");
  await click("确认部分发布");
  await expect(page.getByRole("link", { name: "下载 H5" })).toBeVisible({
    timeout: 12000,
  });
  await page.screenshot({ path: info.outputPath("release.png") });
  const save = page.waitForEvent("download");
  await page.getByRole("link", { name: "下载 H5" }).click();
  const h5 = info.outputPath("recording.h5");
  await (await save).saveAs(h5);
  await click("查看 H5");
  await expect(page.getByText("242 个子载波")).toBeVisible();
  await click("原始包");
  await expect(page.locator(".source .packet-summary")).toContainText(
    "正式选取 100 包",
  );
  await expect(page.locator(".falls canvas")).toBeVisible();
  await click("播放");
  await click("暂停");
  await page.screenshot({
    path: info.outputPath("reader.png"),
    fullPage: true,
  });
  await click("下一点");
  await expect(page.getByText(/没有入选记录/)).toBeVisible();
  await click("返回数据集");
  await page.goto(process.env.LAB_VIEW_URL);
  await page.locator("input[type=file]").setInputFiles(h5);
  await expect(page.getByText("242 个子载波")).toBeVisible();
  const trace = page.locator(".response .trace path").nth(2);
  await page.getByLabel("外观主题").selectOption("light");
  await expect(trace).toHaveCSS("stroke", "rgb(0, 120, 117)");
  await page.getByLabel("外观主题").selectOption("dark");
  await expect(trace).toHaveCSS("stroke", "rgb(108, 222, 202)");
  await click("关闭文件");
  if (existsSync("../docs/result_000.h5")) {
    await page
      .locator("input[type=file]")
      .setInputFiles("../docs/result_000.h5");
    await expect(page.getByText("768 个子载波")).toBeVisible();
    for (const [axis, n] of [
      ["发射点", 10],
      ["接收天线", 16],
      ["发射天线", 2],
    ]) {
      const a = page.getByLabel(axis, { exact: true });
      await a.fill(String(n));
      await a.press("Tab");
      await expect(a).toBeEnabled();
    }
    await page.getByLabel("归一幅度").check();
    await click("仿真真值");
    await expect(page.getByLabel("快照", { exact: true })).toHaveCount(0);
    await expect(page.locator(".response")).toBeVisible();
    await page.screenshot({ path: info.outputPath("sim.png") });
  }
  // Inspect the same captured data through the manager, including its published dependency.
  await page.goto("/");
  await click("管理 Job");
  const drawer = page.getByRole("dialog", { name: "数据管理" });
  const records = drawer.locator("article.record");
  await expect(records).toHaveCount(1);
  await records.getByRole("button", { name: "回收" }).click();
  const warning = page.getByRole("alertdialog");
  await expect(warning).toContainText("存在采集数据");
  await expect(warning).toContainText("2 个 Package");
  await expect(warning).toContainText("4 个 Item");
  await expect(warning).toContainText("1 个发布版本及其 H5");
  await expect(warning).toContainText("已发布数据集");
  await page.screenshot({ path: info.outputPath("impact.png") });
  await warning.getByRole("button", { name: "取消" }).click();
  await click("2 Package");
  await expect(records).toHaveCount(2);
  await drawer.getByLabel("审核状态").selectOption("accepted");
  await expect(records).toHaveCount(1);
  await click("回放");
  await expect(wave.locator("#common")).toHaveText("100 对");
  await click("关闭回放");
  await click("查看 Item");
  await expect(records).toHaveCount(2);
  await records.first().getByRole("button", { name: "备注" }).click();
  await page
    .getByRole("dialog", { name: "修改记录" })
    .getByLabel("备注")
    .fill("传感器正常");
  await click("保存修改");
  const edited = records.filter({ hasText: "传感器正常" });
  await edited.getByRole("button", { name: "回收" }).click();
  await expect(warning).toContainText("同一 Package 内所有接收机的数据");
  await expect(warning).toContainText("2 个 Item");
  await warning.getByRole("button", { name: "取消" }).click();
  await expect(records).toHaveCount(2);
  await click("完整页面");
  await click("表格");
  const table = page.locator(".explorer");
  await expect(table.locator("tbody tr")).toHaveCount(2);
  await table.getByLabel("本页").check();
  await click("预览影响");
  await expect(table).toContainText("导出 2 行");
  const download = page.waitForEvent("download");
  await click("确认导出 CSV");
  expect((await download).suggestedFilename()).toBe("CSI-Lab-items.csv");
  await table.getByLabel("批量操作").selectOption("note");
  await table.getByPlaceholder("追加到整组的备注").fill("空间检查");
  await click("预览影响");
  await expect(table).toContainText("追加到 1 组");
  await click("确认追加备注");
  await expect(table.locator("tbody tr").first()).toContainText("空间检查");
  await table.getByLabel("跨任务搜索").fill("空间检查");
  await table.getByLabel("排序依据").selectOption("snr");
  await expect(table.locator("tbody tr")).toHaveCount(2);
  await table.getByLabel("本页").check();
  await table.getByRole("button", { name: "空间定位" }).first().click();
  await expect(table.locator(".inspector")).toContainText("最近通过");
  await table.getByLabel("空间指标").selectOption("snr");
  await expect(table.locator(".space")).toContainText("噪声底中位数");
  await page.screenshot({ path: info.outputPath("catalog-space.png") });
  await click("回放本组");
  await expect(wave.locator("#common")).toHaveText("100 对");
  await click("关闭回放");
  await click("定位层级");
  await expect(records).toHaveCount(2);
  await expect(drawer.locator('article[aria-current="true"]')).toContainText(
    "已定位",
  );
  await click("表格");
  await expect(table.getByLabel("跨任务搜索")).toHaveValue("空间检查");
  await expect(table.getByLabel("排序依据")).toHaveValue("snr");
  await expect(table.getByLabel("本页")).toBeChecked();
  await click("层级");
  await drawer
    .getByRole("button", { name: "项目", exact: true })
    .first()
    .click();
  await click("表格");
  await expect(table.getByLabel("跨任务搜索")).toHaveValue("");
  await expect(table.getByLabel("本页")).not.toBeChecked();
  await click("关闭管理");
  await click("数据");
  await expect(drawer).toContainText("数据中心");
  await click("关闭管理");
  expect(errors).toEqual([]);
});
