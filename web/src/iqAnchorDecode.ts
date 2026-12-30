import {
  computed,
  onUnmounted,
  reactive,
  ref,
  watch,
  watchEffect,
  type Ref,
} from "vue";
import { api, who } from "./api";
import type { AlignmentIssue } from "./IQAlignmentIssue.vue";

export type AnchorDecode = {
  state: "unavailable" | "ready" | "running" | "failed" | "verified";
  can_start: boolean;
  can_accept: boolean;
  required: "same_event" | "aligned";
  error?: string;
  same_event_verified?: boolean;
  relative_fit_supported?: boolean;
  targets?: string[];
  orders?: string[];
  alignment?: AlignmentIssue & {
    common_samples?: number;
    fit?: {
      offset_samples: number;
      drift_ppm: number;
      validation_residual_samples: number;
    };
  };
};

type Run = {
  run_id: string;
  state: string;
  version: number;
  station_id?: string;
  plan_version_id?: string;
  snapshot?: { preflight?: { readout?: string } };
  recovery?: {
    anchor?: {
      trigger_verified?: boolean;
      storage_confirmed?: boolean;
      restored?: boolean;
    };
  };
  decode?: AnchorDecode;
  transmission?: unknown;
};

// The station and the catalog both show an existing recording. Only explicit
// local consent can start offline work. Polling never submits a command.
export function useAnchorDecode<T extends Run>(
  record: Ref<T | undefined>,
  busy: Ref<boolean>,
) {
  const pending = ref(false),
    fault = ref("");
  const local = computed(
    () =>
      !!who.value?.local &&
      ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname),
  );
  const info = computed(() => {
    const r = record.value;
    const proof = r?.recovery?.anchor;
    if (
      r?.snapshot?.preflight?.readout === "anchor" &&
      !r.transmission &&
      proof?.trigger_verified === true &&
      proof.storage_confirmed === true &&
      proof.restored === true &&
      ["pending_review", "accepted", "rejected"].includes(r.state)
    )
      return r.decode;
  });
  const running = computed(() => info.value?.state === "running");
  const verified = computed(
    () =>
      info.value?.state === "verified" &&
      info.value.same_event_verified === true,
  );
  const blocked = computed(
    () => pending.value || running.value || !!fault.value,
  );
  const canAccept = computed(
    () =>
      !blocked.value &&
      verified.value &&
      record.value?.state === "pending_review" &&
      Number.isSafeInteger(record.value?.version) &&
      info.value?.required === "same_event" &&
      info.value.can_accept === true,
  );
  const canStart = computed(
    () =>
      local.value &&
      record.value?.state === "pending_review" &&
      info.value?.can_start === true &&
      ["ready", "failed"].includes(info.value.state) &&
      Number.isSafeInteger(record.value?.version),
  );
  let active: AbortController | undefined;
  function cancel() {
    active?.abort();
    active = undefined;
    pending.value = false;
    fault.value = "";
  }
  watch(() => record.value?.run_id, cancel, { flush: "sync" });
  onUnmounted(cancel);
  async function load(start: boolean) {
    const before = record.value;
    if (
      !before ||
      !info.value ||
      busy.value ||
      pending.value ||
      (start && (!canStart.value || fault.value))
    )
      return;
    const path = "iq/runs/" + encodeURIComponent(before.run_id);
    const controller = new AbortController();
    active = controller;
    pending.value = true;
    fault.value = "";
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    try {
      if (start)
        await api(
          path + "/decode",
          {},
          "POST",
          before.version,
          controller.signal,
        );
      if (active !== controller || record.value !== before) return;
      const next = await api<T>(
        path,
        undefined,
        "GET",
        undefined,
        controller.signal,
      );
      if (active !== controller || record.value !== before) return;
      if (
        next.run_id !== before.run_id ||
        next.station_id !== before.station_id ||
        next.plan_version_id !== before.plan_version_id ||
        next.snapshot?.preflight?.readout !== "anchor" ||
        !Number.isSafeInteger(next.version) ||
        next.version < before.version ||
        (start && next.version === before.version) ||
        !next.decode
      )
        throw Error("解码回执与本次录制或版本不符。");
      record.value = next;
    } catch (e) {
      if (active === controller && record.value === before) {
        fault.value =
          (controller.signal.aborted ? "查询超时。" : (e as Error).message) +
          (start
            ? " 本次解码结果未确认，请先刷新状态，勿重复提交。"
            : " 请手动刷新解码状态。");
      }
    } finally {
      window.clearTimeout(timeout);
      if (active === controller) {
        active = undefined;
        pending.value = false;
      }
    }
  }
  watchEffect((cleanup) => {
    if (!running.value || pending.value || busy.value || fault.value) return;
    const timer = window.setTimeout(() => load(false), 1500);
    cleanup(() => window.clearTimeout(timer));
  });
  return reactive({
    info,
    local,
    canStart,
    canAccept,
    running,
    verified,
    blocked,
    pending,
    fault,
    start: () => load(true),
    refresh: () => load(false),
  });
}

export type AnchorVerification = ReturnType<typeof useAnchorDecode>;
