<script setup lang="ts">
import { computed, ref } from "vue";
import {
  Activity,
  CircleCheck,
  CircleAlert,
  Ban,
  ClipboardList,
  Clock3,
  ChartNoAxesCombined,
  ChevronDown,
} from "lucide-vue-next";
import type { Dashboard, Status, TicketRow } from "./tickets";
const props = defineProps<{
  records: TicketRow[];
  time: number;
  dashboard?: Dashboard;
}>();
const emit = defineEmits<{ filter: [Status | "all"] }>();
const range = ref(7),
  focus = ref<number | null>(null);
const data = computed(() =>
  props.dashboard
    ? props.dashboard.days
        .slice(-range.value)
        .map((d) => ({
          ...d,
          label: Number(d.day.slice(5, 7)) + "/" + d.day.slice(8),
        }))
    : Array.from({ length: range.value }, (_, i) => {
        const d = new Date(props.time);
        d.setDate(d.getDate() - range.value + 1 + i);
        const same = (n: number) =>
          new Date(n).toDateString() === d.toDateString();
        return {
          label: d.getMonth() + 1 + "/" + String(d.getDate()).padStart(2, "0"),
          submitted: props.records.filter((t) => same(t.created)).length,
          finished: props.records.filter(
            (t) => ["passed", "failed"].includes(t.status) && same(t.updated),
          ).length,
        };
      }),
);
const total = computed(() => data.value.reduce((n, d) => n + d.submitted, 0));
const max = computed(() =>
  2 * Math.ceil(Math.max(2, ...data.value.map((d) => Math.max(d.submitted, d.finished))) / 2),
);
const x = (i: number) => 6 + (488 * i) / (range.value - 1),
  y = (v: number) => 77 - (66 * v) / max.value;
function line(k: "submitted" | "finished") {
  return data.value
    .map((d, i) => {
      if (!i) return "M" + x(0) + "," + y(d[k]);
      const m = (x(i - 1) + x(i)) / 2;
      return (
        "C" +
        m +
        "," +
        y(data.value[i - 1][k]) +
        " " +
        m +
        "," +
        y(d[k]) +
        " " +
        x(i) +
        "," +
        y(d[k])
      );
    })
    .join(" ");
}
const stats = computed(
  () =>
    [
      { key: "all", label: "提测总数", icon: ClipboardList, shade: "violet" },
      { key: "failed", label: "未通过", icon: CircleAlert, shade: "rose" },
      { key: "blocked", label: "已阻塞", icon: Ban, shade: "amber" },
      { key: "running", label: "执行中", icon: Activity, shade: "blue" },
      { key: "queued", label: "待执行", icon: Clock3, shade: "amber" },
      { key: "passed", label: "已通过", icon: CircleCheck, shade: "mint" },
    ] as const,
);
</script>
<template>
  <section class="overview-grid" aria-label="提测概览">
    <div class="stat-grid">
      <button
        v-for="s in stats"
        :key="s.key"
        class="stat-card"
        :class="s.shade"
        @click="emit('filter', s.key)"
      >
        <span class="stat-heading"
          ><span class="stat-icon"><component :is="s.icon" :size="17" /></span
          >{{ s.label }}</span
        ><strong>{{
          dashboard
            ? (dashboard.counts[s.key] ?? 0)
            : s.key === "all"
              ? records.length
              : records.filter((t) => t.status === s.key).length
        }}</strong>
      </button>
    </div>
    <div class="trend-card">
      <div class="trend-head">
        <div class="trend-title">
          <span class="trend-emblem"><ChartNoAxesCombined :size="16" /></span>
          <h2>提测趋势</h2>
        </div>
        <label class="range-select"
          ><select
            v-model.number="range"
            aria-label="趋势日期范围"
            @change="focus = null"
          >
            <option :value="7">近 7 天</option>
            <option :value="14">近 14 天</option></select
          ><ChevronDown :size="13"
        /></label>
      </div>
      <div class="trend-metric">
        <strong>{{ total }}</strong><span>次提测</span>
      </div>
      <div class="plot" @mouseleave="focus = null">
        <div class="chart-ticks" aria-hidden="true">
          <span v-for="v in [max, max / 2, 0]" :key="v" :style="{ top: (y(v) / 87 * 100) + '%' }">{{ v }}</span>
        </div>
        <svg
          viewBox="0 0 500 87"
          preserveAspectRatio="none"
          role="img"
          :aria-label="'近 ' + range + ' 天提测与完成趋势'"
        >
          <defs>
            <linearGradient id="chart-fill" x1="0" x2="0" y1="0" y2="1">
              <stop stop-color="#a285ff" stop-opacity=".45" />
              <stop offset="1" stop-color="#7965ff" stop-opacity=".02" />
            </linearGradient>
          </defs>
          <line
            v-for="v in [max, max / 2, 0]"
            :key="v"
            x1="0"
            x2="500"
            :y1="y(v)"
            :y2="y(v)"
            stroke="#c6b8ff"
            opacity=".22"
            stroke-dasharray="3 5"
            vector-effect="non-scaling-stroke"
          />
          <path
            :d="line('submitted') + ' L494,86 L6,86 Z'"
            fill="url(#chart-fill)"
          />
          <path
            :d="line('finished')"
            fill="none"
            stroke="#75daca"
            stroke-width="1.8"
            stroke-dasharray="4 4"
            vector-effect="non-scaling-stroke"
          />
          <path
            :d="line('submitted')"
            fill="none"
            stroke="#b59bff"
            stroke-width="2.7"
            vector-effect="non-scaling-stroke"
          />
        </svg>
        <i v-if="data.length" class="chart-marker" aria-hidden="true" :style="{
          left: (x(focus ?? data.length - 1) / 500 * 100) + '%',
          top: (y(data[focus ?? data.length - 1].submitted) / 87 * 100) + '%'
        }" />
        <div class="plot-hits">
          <button
            v-for="(d, i) in data"
            :key="i"
            :aria-label="
              d.label + ' 提测 ' + d.submitted + ' 完成 ' + d.finished
            "
            @focus="focus = i"
            @blur="focus = null"
            @mouseenter="focus = i"
            @click="focus = i"
          />
        </div>
        <span
          v-if="focus !== null"
          class="chart-tip"
          :style="{ left: Math.min(72, (focus / (range - 1)) * 90) + '%' }"
          >提测 {{ data[focus].submitted }} · 完成
          {{ data[focus].finished }}</span
        >
      </div>
      <div class="x-axis">
        <span
          v-for="v in data.filter(
            (_, i) => range === 7 || i % 2 === 0 || i === range - 1,
          )"
          :key="v.label"
          >{{ v.label }}</span
        >
      </div>
      <div class="legend">
        <span><i />提测数</span><span><i />完成数</span>
      </div>
    </div>
  </section>
</template>
