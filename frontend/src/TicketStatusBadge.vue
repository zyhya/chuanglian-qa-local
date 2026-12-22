<script setup lang="ts">
import { computed } from "vue";
import StageHint from "./StageHint.vue";
import { acceptanceStates, reviewPreflightLabels, ticketStates, ticketStatus, type StageSnapshot, type TicketStatusDisplay } from "./tickets";

const props = defineProps<{ ticket: TicketStatusDisplay; qaHref?: string; progress?: StageSnapshot }>();
const smokeLabels = { passed: "冒烟通过", failed: "冒烟未通过", blocked: "冒烟阻塞" } as const;
const originalLabel = computed(() => ticketStates[ticketStatus(props.ticket.status, props.ticket.resultSuite)]);
const reviewPreflight = computed(() => {
  if (props.ticket.status === "queued" || props.ticket.status === "running") return undefined;
  return props.ticket.reviewPreflight?.state ?? props.ticket.reviewPreflightState ?? undefined;
});
const reviewPreflightLabel = computed(() => reviewPreflight.value === "awaiting_start" ? "待执行" : reviewPreflight.value ? reviewPreflightLabels[reviewPreflight.value] : "");
const qaBadge = computed(() => {
  const { requirementQa, status } = props.ticket;
  if (!requirementQa) return;
  if (requirementQa.awaitingReply) return {label: "待需求答疑", tone: "blocked"};
  if (status === "running") return {label: "答复评审中", tone: "running"};
  if (status === "queued") return {label: "答复评审排队中", tone: "queued"};
  return {label: "答复待评审", tone: "blocked"};
});
const reviewBlocked = computed(() => {
  const ticket = props.ticket;
  if (ticket.status !== "blocked" || ticket.acceptance?.state !== "review" || ticket.reviewPreflightState || ticket.smokeOutcome) return false;
  const stage = props.progress?.stage ?? ticket.progress?.stage ?? "";
  if (stage && /评审|需求答疑/.test(stage)) return true;
  const result = ticket.result;
  return Boolean(result && !result.counts && !result.runId && /评审|复核|覆盖|答疑/.test(result.note || ""));
});
const snapshot = computed(() => {
  if (reviewBlocked.value) {
    return {
      stage: "评审阻塞",
      tone: "blocked",
      detail: props.progress?.detail || props.ticket.result?.note || "需求或用例评审尚未通过，暂未进入测试执行。",
    };
  }
  const { status, acceptance, resultSuite, suite, smokeOutcome } = props.ticket;
  if (!acceptance || status === "queued" || status === "running" || acceptance.state === "pending") return;
  const lines = [
    "原执行结果 · " + ticketStates[ticketStatus(acceptance.execution, resultSuite)],
    `缺陷 ${acceptance.defects} 条 · 未关闭 ${acceptance.open} 条 · 已关闭 ${acceptance.defects - acceptance.open} 条`,
    `直接关闭 ${acceptance.dismissed} 条 · 用例人工放行 ${acceptance.waived} 条`,
  ];
  if (resultSuite === "smoke" && suite === "regression") lines.push("当前验收范围为冒烟阶段，完整回归尚未完成。");
  if (acceptance.state === "review") lines.push(acceptance.outstanding
    ? `还有 ${acceptance.outstanding} 条用例未满足验收条件。` : "执行结果不完整，请核对报告。");
  const label = acceptanceStates[acceptance.state];
  return smokeOutcome && acceptance.state !== "manual" && acceptance.state !== "retested"
    ? { stage: smokeLabels[smokeOutcome], tone: smokeOutcome, detail: [label, ...lines].join("\n") }
    : { stage: label, tone: acceptance.state, detail: lines.join("\n") };
});
</script>

<template>
  <a v-if="qaBadge && qaHref" :href="qaHref" class="badge" :class="qaBadge.tone" @click.stop><i />{{ qaBadge.label }}</a>
  <span v-else-if="qaBadge" class="badge" :class="qaBadge.tone"><i />{{ qaBadge.label }}</span>
  <span v-else-if="reviewPreflight" class="badge" :class="reviewPreflight === 'checking' ? 'running' : reviewPreflight === 'awaiting_start' ? 'queued' : 'blocked'">
    <i />{{ reviewPreflightLabel }}
  </span>
  <StageHint v-else-if="snapshot" :snapshot="snapshot" :tone="snapshot.tone" />
  <span v-else class="badge" :class="ticket.smokeOutcome ?? ticket.status"><i />{{ ticket.smokeOutcome ? smokeLabels[ticket.smokeOutcome] : originalLabel }}</span>
</template>
