<script setup lang="ts">
import { Monitor, Moon, Sun, Clock3, ChevronDown } from "lucide-vue-next";
import { mode, themes } from "./theme";
</script>
<template>
  <label class="appearance" :title="'外观 · ' + themes[mode]">
    <component
      :is="{ system: Monitor, dark: Moon, light: Sun, auto: Clock3 }[mode]"
    />
    <span>{{
      mode === "auto" ? "定时切换" : themes[mode]
    }}</span><ChevronDown />
    <select v-model="mode" aria-label="外观主题">
      <option v-for="(name, key) in themes" :key="key" :value="key">
        {{ name }}
      </option>
    </select>
  </label>
</template>
<style scoped>
.appearance {
  position: relative;
  display: flex;
  align-items: center;
  gap: 7px;
  min-height: 38px;
  padding: 0 10px;
  border-radius: 7px;
  color: var(--nav-muted);
  white-space: nowrap;
  cursor: pointer;
}
.appearance svg {
  height: 17px;
  width: 17px;
  flex-shrink: 0;
}
.appearance svg:last-of-type {
  width: 13px;
}
.appearance:hover,
.appearance:focus-within {
  background: var(--nav-highlight);
  color: var(--nav-ink);
}
.appearance:focus-within {
  outline: 2px solid var(--nav-mark);
}
.appearance select {
  position: absolute;
  inset: 0;
  height: 100%;
  opacity: 0;
  cursor: pointer;
  color: var(--ink);
  background: var(--panel);
}
@media (max-width: 960px) {
  .appearance {
    padding: 0 6px;
  }
  .appearance span,
  .appearance svg:last-of-type {
    display: none;
  }
}
</style>
