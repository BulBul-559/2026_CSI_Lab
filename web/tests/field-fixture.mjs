import { expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

export async function publish(
  page,
  total = 24,
  multi = false,
  settleMs = multi ? 0 : 2500,
  referenceOrientations = [],
  { required = true, direction = "DL" } = {},
) {
  const send = async (path, data, version, method = "POST") => {
    const res = await page.request.fetch("/api/v1/" + path, {
      method,
      data,
      headers: {
        "Idempotency-Key": randomUUID(),
        ...(version && { "If-Match": JSON.stringify(String(version)) }),
      },
    });
    expect(res.ok(), path + " " + (await res.text())).toBeTruthy();
    return res.json();
  };
  const get = async (path) =>
    (await page.request.get("/api/v1/" + path)).json();
  const project = await send("projects", {
    name: "站间切换-" + randomUUID().slice(0, 8),
    place: "现场终端",
    owner: "仿真",
  });
  const scene = await send(
    "projects/" + project.project_id + "/scenes",
    {
      description: "现场采集",
      frame: {
        origin: "西南角",
        axis_directions: ["north", "east", "up"],
        handedness: "left",
        ground_z_m: 0,
        reference: "底座",
      },
    },
    project.version,
  );
  const layout = await send("scenes/" + scene.scene_version_id + "/layouts", {
    name: "现场采集",
  });
  const id = "jobs/" + layout.job_id;
  const point = (code, x, y) => ({
    code,
    xyz_m: [x, y, 1],
    reference: "天线中心",
  });
  await send(id + "/tx-sites", { items: [point("T01", 0, 4)] });
  await send(id + "/locations", {
    items: [
      point("R00", 0, 1),
      ...Array.from({ length: total }, (_, i) =>
        point(
          "R" + String(i + 1).padStart(2, "0"),
          1 + Math.floor(i / 6),
          1 + (i % 6),
        ),
      ),
    ],
  });
  const tx = await get(id + "/tx-sites"),
    rx = await get(id + "/locations");
  const locked = await send(
    id + "/lock-layout",
    { tx_hash: tx.layout_hash, rx_hash: rx.layout_hash },
    (await get(id)).version,
  );
  const [a, b, s] = (await get("devices")).items;
  const setup = await send(
    id,
    {
      name: "现场采集",
      direction,
      tx_site_ids: [tx.items[0].tx_site_id],
      radio_options: (multi ? [11, 6] : [11]).map((channel) => ({
        channel,
        mode_id: 4,
        period_us: 10000,
      })),
      device_sets: [
        {
          tx_device_id: direction === "UL" ? b.device_id : s.device_id,
          rx: [
            {
              role: "A",
              device_id: a.device_id,
              movement: "fixed",
              purpose: "reference",
            },
            {
              role: "B",
              device_id: direction === "UL" ? s.device_id : b.device_id,
            },
          ],
        },
      ],
    },
    locked.version,
    "PUT",
  );
  const args = {
    stations: rx.items.slice(1).map((p, i) => ({
      required,
      rx: [
        {
          role: "A",
          location_id: rx.items[0].location_id,
          orientation: referenceOrientations[i],
        },
        { role: "B", location_id: p.location_id },
      ],
    })),
    combinations: multi ? ["0.0.0", "0.1.0"] : ["0.0.0"],
    capture: { target_count: 100, settle_ms: settleMs },
  };
  const { preview_hash: hash } = await send(id + "/task-preview", args);
  const tasks = (
    await send(id + "/tasks", { ...args, preview_hash: hash }, setup.version)
  ).items;
  for (const task of tasks) {
    const { plan_version_id, base_plan_version_id, preview_hash } = task;
    await send(
      "tasks/" + task.task_id + "/publish-plan",
      { plan_version_id, base_plan_version_id, preview_hash },
      task.version,
    );
  }
  const { plan_version_id } = tasks[0];
  const stops = (await get("plans/" + plan_version_id + "/stations")).items;
  async function queue(options = {}) {
    const scope = { task_ids: tasks.map((t) => t.task_id), ...options };
    const { preview_hash } = await send(id + "/queues/preview", scope);
    return send(id + "/queues", { scope, preview_hash });
  }
  return {
    stops,
    name: project.name,
    jobId: layout.job_id,
    plan_version_id,
    send,
    queue,
    tasks,
  };
}
