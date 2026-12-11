<script setup lang="ts">
import { computed } from "vue";
import type { Ticket } from "./tickets";

const props = defineProps<{ ticket: Ticket }>();
const labels = { pending: "待开始", in_progress: "进行中", done: "已完成", blocked: "阻塞" };
const steps = computed(() => {
  const events = props.ticket.events;
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i];
    if (e.workflow?.batch === 0) return e.workflow.steps;
    if (e.text === "执行器已领取任务" || /^第 \d+ 次提测已重新排队$/.test(e.text)) break;
  }
  return [];
});
const completed = computed(() => steps.value.filter((s) => s.state === "done").length);
const isRunning = computed(() => props.ticket.status === "running");
const summary = computed(() => {
  if (props.ticket.status === "queued") return "等待执行器领取任务";
  const items = steps.value;
  if (!items.length) return isRunning.value ? "等待执行器回传流程阶段" : "";
  const current = items.findIndex((s) => s.state === "blocked");
  const active = items.findIndex((s) => s.state === "in_progress");
  const next = items.findIndex((s) => s.state === "pending");
  const index = current >= 0 ? current : active >= 0 ? active : next;
  if (index < 0) return "流程阶段全部完成";
  const step = items[index];
  const label = isRunning.value
    ? labels[step.state]
    : step.state === "blocked" ? "阻塞" : "结束时未完成";
  return `第 ${index + 1}/${items.length} 步 · ${step.name}（${label}）`;
});
</script>

<template>
  <div v-if="summary" class="workflow-progress">
    <strong aria-live="polite">{{ summary }}</strong>
    <details v-if="steps.length">
      <summary>查看流程步骤 · 已完成 {{ completed }}/{{ steps.length }}</summary>
      <ol>
        <li v-for="s in steps" :key="s.name">
          <span>{{ s.name }}</span><small :class="s.state">{{ labels[s.state] }}</small>
        </li>
      </ol>
    </details>
  </div>
</template>

<style scoped>
.workflow-progress { margin: 0 0 12px; padding: 12px 14px; background: #f7f6fc; border: 1px solid #e7e2f4; border-radius: 8px; }
strong { font-size: 14px; color: #3f3459; }
summary { cursor: pointer; margin-top: 6px; font-size: 12px; color: #655987; }
ol { margin: 10px 0 0; padding-left: 24px; }
li { padding: 3px 0 3px 2px; font-size: 13px; }
small { float: right; color: #65616c; }
.done { color: #217348; }
.in_progress { color: #6048a6; }
.blocked { color: #9b491b; }
</style>
