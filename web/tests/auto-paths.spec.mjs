import { test, expect } from "@playwright/test";
import { inspect, cacheTarget } from "../src/devices.ts";

const link = (path, node_id = "PC-A") => ({
  node_id,
  node_name: node_id,
  port: path === "usb" ? "COM9" : path,
  available: true,
  path,
  state: path === "usb" ? "detected" : "unverified",
});
const device = (device_id, ...links) => ({
  device_id,
  links,
  label: device_id,
  state: "detected",
});
const tx = (sender, ...receivers) => ({
  tx_device_id: sender,
  tx_path: "usb",
  rx: receivers.map((id) => ({ device_id: id, path: "usb" })),
});
const here = {
  devices: [
    device("C5 A", link("cache"), link("air")),
    device("C5 B", link("usb")),
    device("S31", link("usb"), link("ethernet")),
  ],
};
test("独立供电的 C5 由收发角色决定接法，旧 USB 计划不变", () => {
  const original = tx("C5 A", "C5 B");
  const frozen = structuredClone(original);
  const sender = inspect(original, here);
  expect(sender.warnings).toEqual([]);
  expect(sender.labels.join(" ")).toContain("无线控制");
  expect(sender.cached).toHaveLength(0);
  expect(original).toEqual(frozen);
  const rx = inspect(tx("C5 B", "C5 A"), here);
  expect(rx.warnings).toEqual([]);
  expect(rx.labels.join(" ")).toContain("无线缓存");
  expect(cacheTarget(rx.cached, 1024)).toBe(1024);
});
test("无线 S31 可经同一上位机的任一 USB C5 控制，不能搭配缓存", () => {
  const scan = {
    devices: [
      device("S31", link("air")),
      device("C5 A", link("usb", "MiniHost")),
      device("C5 B", link("usb")),
    ],
  };
  expect(inspect(tx("S31", "C5 A"), scan).warnings.join(" ")).toContain("桥接");
  expect(inspect(tx("S31", "C5 A", "C5 B"), scan).warnings).toEqual([]);
  scan.devices[1] = device("C5 A", link("cache"));
  expect(inspect(tx("S31", "C5 A", "C5 B"), scan).warnings.join(" ")).toContain(
    "缓存",
  );
});
test("同节点的无线控制和无线缓存可切换，离线和冲突不允许接管", () => {
  const scan = structuredClone(here);
  scan.devices[0].state = "conflict";
  expect(inspect(tx("C5 A", "C5 B"), scan).warnings.join(" ")).toContain(
    "归属冲突",
  );
  scan.devices[0] = device("C5 A", link("cache", "MiniHost"));
  expect(inspect(tx("S31", "C5 A"), scan).warnings.join(" ")).toContain(
    "同节点",
  );
  scan.devices[0].links[0].available = false;
  scan.devices[0].state = "offline";
  expect(inspect(tx("S31", "C5 A"), scan).warnings.join(" ")).toContain("离线");
});
