<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { ArrowUpDown, ChevronRight, Download, Filter, Play, Search, ShieldCheck } from "lucide-vue-next";
import Modal from "./Modal.vue";
import ManualDefectModal from "./ManualDefectModal.vue";
import BlockReason from "./BlockReason.vue";
import { explainBlockReason, type BlockExplanation } from "./blockReasons";
import ExecutionHistory from "./ExecutionHistory.vue";
import { caseSearchText, isSmoke, priorityClass, priorityLabel, sortByPriority, type PriorityOrder } from "./caseMeta";
import { reportFileUrl, type BatchReport } from "./executionReports";
import { api } from "./api";
import { createUuid } from "./uuid";
import {
  fileTypes,
  ticketSections,
  states,
  type Space,
  type Status,
  type Ticket,
} from "./tickets";

import { canManuallyPass, caseOutcomeDetails, caseResult, dataPlanModes, manualPassNote, type Activity, type Case, type CaseBook, type DataRequirement, type ManualCaseTarget, type Outcome, type Run } from "./casework";
import PreflightPanel from "./PreflightPanel.vue";
import { changed, setCaseSmoke } from "./quality";
import { changeDemoManualPass, demoCaseBook, recordDemoBatch, exportDemoRecords, ticketStorageKey } from "./demoDossier";
const props = defineProps<{
  ticket: Ticket;
  space: Space;
  revisions: Record<string, string>;
  view: "cases" | "runs";
  reports: BatchReport[];
  reportError: string;
  readOnly?: boolean;
  canReportDefect?: boolean;
}>();
defineEmits<{ viewReport: [ref: string]; review: [] }>();
const selectedReportRefs = computed(() => new Set(props.reports.map(report => report.ref)));
const primaryReports = computed(() => props.reports.filter(report => !report.ref.startsWith("b")));
const attemptsWithoutReport = computed(() =>
  book.value?.attempts.filter(attempt => !selectedReportRefs.value.has("t" + attempt.number)) ?? [],
);
const checks = ref<InstanceType<typeof PreflightPanel>>();
const book = ref<CaseBook>(),
  error = ref(""),
  submitting = ref(false);
const filter = ref<"all" | "smoke">("all"),
  selected = ref<string[]>([]),
  selectedFeatureIds = ref<string[]>([]),
  page = ref(1);
const query = ref("");
const blockReasonQuery = ref("");
const resultFilter = ref("");
const prioritySort = ref<PriorityOrder>("default");
const detailId = ref("");
const manualDecision = ref<{
  action: "pass" | "revoke" | "batch";
  cases: (ManualCaseTarget & { title: string; status: string })[];
  skipped: number;
}>();
const manualRemark = ref("");
const manualError = ref("");
const manualNotice = ref("");
const savingManual = ref(false);
const manualDefectCase = ref<Case>();
const smokeBusy = ref("");
const preflightOpen = ref(false);
const url = () => "tickets/" + props.ticket.id;
const reportDefect = computed(() => Boolean(props.canReportDefect) || !props.readOnly);
const showActionColumn = computed(() => !props.readOnly || reportDefect.value);
const active = (status: Status) => status === "queued" || status === "running";
const activity = ref<Activity>();
const activeRuns = computed(
  () =>
    activity.value?.runs ??
    book.value?.runs.filter((r) => active(r.status)) ??
    [],
);
const locked = computed(
  () =>
    active(props.ticket.status) ||
    activeRuns.value.some((r) => r.mode === "design"),
);
const awaitingStart = computed(() => props.ticket.reviewPreflight?.state === "awaiting_start" || props.ticket.reviewPreflightState === "awaiting_start");
const preflightAvailable = computed(() => Boolean(
  props.ticket.productId && book.value?.cases.length && !locked.value &&
  (!props.ticket.result?.awaitingQA || awaitingStart.value),
));
const executionLocked = computed(() => locked.value || activeRuns.value.length > 0 || Boolean(activity.value?.executionBlock || (props.ticket.result?.awaitingQA && !awaitingStart.value)));
const blockingNotice = computed(() => {
  if (props.ticket.status !== "blocked") return "";
  if (activeRuns.value.length > 0) return "";
  if (props.ticket.result?.awaitingQA && props.ticket.result.note) return props.ticket.result.note;
  return activity.value?.executionBlock || "";
});
const occupied = computed(
  () => new Set(activeRuns.value.flatMap((r) => r.caseIds)),
);
const featureNodes = computed(() => book.value?.functionTree?.nodes ?? []);
const featureCaseIdsByNode = computed(() => {
  const available = new Set((book.value?.cases ?? []).map((item) => item.id));
  return new Map(featureNodes.value.map((node) => [
    node.featureId,
    node.caseIds.filter((code) => available.has(code)),
  ]));
});
const caseFeatures = computed(() => {
  const byCase = new Map<string, { id: string; name: string }[]>();
  for (const node of featureNodes.value) {
    for (const code of featureCaseIdsByNode.value.get(node.featureId) ?? []) {
      const items = byCase.get(code) ?? [];
      if (!items.some((item) => item.id === node.featureId)) {
        items.push({ id: node.featureId, name: node.featurePoint });
      }
      byCase.set(code, items);
    }
  }
  return byCase;
});
function caseFeaturesFor(c: Case) {
  return caseFeatures.value.get(c.id) ?? [];
}
function caseModule(c: Case) {
  return String(c.definition["测试模块"] ?? "").trim();
}
function caseFeatureTitle(c: Case) {
  const features = caseFeaturesFor(c);
  const module = caseModule(c);
  return [
    module,
    features.length ? "功能点：" + features.map((item) => item.id + " " + item.name).join("、") : "",
  ].filter(Boolean).join("\n");
}
const featureFilterActive = computed(() => selectedFeatureIds.value.length > 0);
const selectedFeatureCaseIds = computed(() => new Set(
  selectedFeatureIds.value.flatMap((id) => featureCaseIdsByNode.value.get(id) ?? []),
));
const selectedFeatureCaseCount = computed(() => selectedFeatureCaseIds.value.size);
function featureCaseCount(node: { featureId: string }) {
  return featureCaseIdsByNode.value.get(node.featureId)?.length ?? 0;
}
const caseEditingLocked = computed(() => locked.value || activeRuns.value.length > 0);
const liveRows = computed(() => {
  const rows = new Map<string, Outcome>();
  for (const o of activity.value?.primary ?? []) rows.set(o.case_id, o);
  for (const run of activeRuns.value) {
    for (const id of run.caseIds)
      rows.set(id, {
        case_id: id,
        status: run.preparationOnly
          ? (run.status === "queued" ? "数据准备排队中" : "数据准备中")
          : (run.status === "queued" ? "排队中" : "等待单条回传"),
      });
    for (const o of run.outcomes) rows.set(o.case_id, o);
  }
  if (active(props.ticket.status) && !activeRuns.value.length) {
    const waiting = props.ticket.status === "queued" ? "排队中" : "等待单条回传";
    for (const c of book.value?.cases ?? []) {
      if (!rows.has(c.id)) rows.set(c.id, { case_id: c.id, status: waiting });
    }
  }
  return rows;
});
const currentRuns = computed(() => {
  const finished = (book.value?.runs ?? []).filter((r) => !active(r.status));
  return [...activeRuns.value, ...finished].sort((a, b) => b.id - a.id);
});
const batchNumbers = computed(() => new Map([...currentRuns.value].sort((a, b) => a.id - b.id)
  .map((run, index) => [run.id, run.number ?? index + 1])));
const historyTicket = computed(() => {
  if (props.space === "team") return props.ticket;
  const logs = currentRuns.value.map(run => ({
    at: run.updated,
    text: (run.mode === "design" ? "用例设计" : (run.scopeLabel || "选定用例执行")) + ` #${run.id} · ${run.note}`,
  }));
  return { ...props.ticket, events: [...props.ticket.events, ...logs].sort((a, b) => a.at - b.at) };
});
const activeSelections = computed(() =>
  activeRuns.value.filter((r) => r.mode === "execute"),
);
function runSummary(run: Run) {
  const counts = new Map<string, number>();
  for (const row of run.outcomes)
    counts.set(row.status, (counts.get(row.status) ?? 0) + 1);
  const details = ["执行中", "已采集证据，待回传", "已通过", "未通过", "阻塞"]
    .filter((s) => counts.has(s))
    .map(
      (s) =>
        (s === "已采集证据，待回传" ? "已有证据" : s) + " " + counts.get(s),
    );
  const waiting =
    run.caseIds.length -
    run.outcomes.filter(
      (o) => o.status !== "等待单条回传" && o.status !== "待执行",
    ).length;
  if (waiting > 0 && run.status === "running")
    details.push((run.preparationOnly ? "待准备 " : "待回传 ") + waiting);
  return [
    `${run.scopeLabel ? run.scopeLabel + " · " : ""}${run.preparationOnly ? "数据准备批次" : "用例批次"} #${run.id} · ${states[run.status]} · 共 ${run.caseIds.length} 条`,
    ...details,
  ].join("，");
}
const smokeCount = computed(
  () => book.value?.cases.filter((c) => c.smoke).length ?? 0,
);
function statusOf(c: Case) {
  return liveRows.value.get(c.id)?.status ?? caseResult(c);
}
function manuallyPassed(c: Case) { return !liveRows.value.has(c.id) && Boolean(c.manualPass?.length); }
function caseBlockDetails(c: Case) {
  if (manuallyPassed(c) || !["阻塞", "已阻塞"].includes(statusOf(c))) return undefined;
  const live = liveRows.value.get(c.id);
  const preconditions = show(c.definition["前置条件"]);
  if (!live && c.preparation?.state === "blocked") {
    const raw = c.preparation.reason || "";
    return { block: explainBlockReason(raw, preconditions), raw };
  }
  const outcome = live ?? c.outcome;
  if (!outcome) return undefined;
  const detail = caseOutcomeDetails(outcome, preconditions);
  if (!detail.block) return undefined;
  return {
    block: detail.block,
    raw: [outcome.reason, outcome.actual_result]
      .filter((value): value is string => typeof value === "string")
      .join("\n"),
  };
}
function blockReasonText(c: Case) {
  const details = caseBlockDetails(c);
  if (!details) return "";
  return [details.block.summary, details.block.next, details.block.original, details.raw]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}
function matchesBlockReason(c: Case, terms: string[]) {
  if (!terms.length) return true;
  const text = blockReasonText(c);
  return Boolean(text) && terms.every((term) => text.includes(term));
}
function directManualPass(c: Case) { return manuallyPassed(c) && c.manualPass!.some(decision => !decision.issue); }
function manualAction(c: Case) {
  return directManualPass(c) ? "撤销人工通过" : canManuallyPass(c) ? "人工通过" : "";
}
function canExecute(c: Case) {
  return !executionLocked.value && !c.manual && !occupied.value.has(c.id);
}
function canPass(c: Case) {
  return !locked.value && !occupied.value.has(c.id) && canManuallyPass(c);
}
async function toggleSmoke(c: Case) {
  if (props.readOnly || caseEditingLocked.value || smokeBusy.value || props.ticket.sourceTicketId) return;
  smokeBusy.value = c.id;
  error.value = "";
  const target = !isSmoke(c.definition);
  try {
    await setCaseSmoke(props.space, props.ticket, c.id, target);
    manualNotice.value = target
      ? `已将 ${c.id} 标记为冒烟用例，需提交增量复核后生效。`
      : `已取消 ${c.id} 的冒烟标记，需提交增量复核后生效。`;
    await load();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    smokeBusy.value = "";
  }
}
function openManualDecision(c?: Case) {
  if (props.readOnly || savingManual.value || submitting.value || locked.value) return;
  if (c && (!c.manualVersion || !manualAction(c) || occupied.value.has(c.id))) return;
  const rows = c ? [c] : selectedForPass.value;
  if (!rows.length) return;
  manualDecision.value = {
    action: !c ? "batch" : directManualPass(c) ? "revoke" : "pass",
    cases: rows.map(row => ({
      code: row.id, title: String(row.definition["用例标题"] || row.id),
      version: row.manualVersion!, status: statusOf(row),
    })),
    skipped: c ? 0 : selectedRows.value.length - rows.length,
  };
  manualNotice.value = "";
  manualRemark.value = "";
  manualError.value = "";
}
function openManualDefect(c: Case) {
  if (!reportDefect.value || locked.value || occupied.value.has(c.id)) return;
  detailId.value = "";
  manualNotice.value = "";
  manualDefectCase.value = c;
}
function manualDefectCreated(notice: string) {
  manualDefectCase.value = undefined;
  manualNotice.value = notice;
  void load();
}
async function saveManualDecision() {
  const decision = manualDecision.value;
  if (!decision || savingManual.value) return;
  savingManual.value = true;
  manualError.value = "";
  try {
    const targets = decision.cases.map(({ code, version }) => ({ code, version }));
    const remark = manualRemark.value.trim();
    const batch = decision.action === "batch";
    if (props.space === "demo") {
      changeDemoManualPass(props.ticket, targets, decision.action === "revoke" ? "revoke" : "pass", remark);
    } else if (batch) {
      await api(url() + "/casework/manual-pass/batch", "POST", { cases: targets, remark });
    } else {
      await api(url() + "/casework/manual-pass", "POST", { ...targets[0], action: decision.action, remark });
    }
    if (batch) {
      selected.value = [];
      manualNotice.value = `已将 ${targets.length} 条用例标记为人工通过${decision.skipped ? "，跳过 " + decision.skipped + " 条已通过用例" : ""}。`;
    }
    manualDecision.value = undefined;
    await load();
  } catch (e) {
    manualError.value = (e as Error).message;
    await load();
  } finally {
    savingManual.value = false;
  }
}
function accepted(c: Case) {
  return !liveRows.value.has(c.id) && Boolean(c.outcome?.manualAcceptance);
}
const statusTone: Record<string, string> = {
  已通过: "positive", 未通过: "negative", 阻塞: "warning", 已阻塞: "warning",
  执行中: "active", 排队中: "active", 等待单条回传: "active", "已采集证据，待回传": "active",
  数据准备排队中: "active", 数据准备中: "active",
};
const resultOptions = computed(() => {
  const cases = book.value?.cases ?? [];
  const statuses = new Set(cases.map(statusOf));
  if (cases.some(manuallyPassed)) statuses.add("手动通过");
  if (cases.some(accepted)) statuses.add("人工放行");
  if (resultFilter.value) statuses.add(resultFilter.value);
  return [...statuses];
});
const filtered = computed(() => {
  const term = query.value.trim().toLowerCase();
  const blockTerms = blockReasonQuery.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const rows = (book.value?.cases ?? []).filter(c =>
    (filter.value === "all" || c.smoke) &&
    (!featureFilterActive.value || selectedFeatureCaseIds.value.has(c.id)) &&
    (!resultFilter.value || (resultFilter.value === "人工放行" ? accepted(c)
      : resultFilter.value === "手动通过" ? manuallyPassed(c) : statusOf(c) === resultFilter.value)) &&
    matchesBlockReason(c, blockTerms) &&
    caseSearchText(c.id, c.definition).includes(term),
  );
  return sortByPriority(rows, prioritySort.value, (row) => row.definition);
});
const detail = computed(() => book.value?.cases.find(c => c.id === detailId.value));
const liveDetail = computed(() => liveRows.value.get(detailId.value));
const detailPreconditions = computed(() => show(detail.value?.definition["前置条件"]));
const liveFeedback = computed(() => liveDetail.value && caseOutcomeDetails(liveDetail.value, detailPreconditions.value));
const previousFeedback = computed(() => detail.value?.outcome && caseOutcomeDetails(detail.value.outcome, detailPreconditions.value));
const preparationFeedback = computed(() => {
  const preparation = detail.value?.preparation;
  return preparation?.state === "blocked" ? explainBlockReason(preparation.reason, detailPreconditions.value) : undefined;
});
const selectable = computed(() => new Set(filtered.value.filter(c => canExecute(c) || canPass(c)).map(c => c.id)));
const selectedRows = computed(() => {
  const ids = new Set(selected.value);
  return filtered.value.filter(c => ids.has(c.id) && selectable.value.has(c.id));
});
const selectedForPass = computed(() => selectedRows.value.filter(canPass));
const executionIds = computed(() => selectedRows.value.filter(canExecute).map(c => c.id));
const featureExecutionIds = computed(() =>
  featureFilterActive.value ? filtered.value.filter(canExecute).map(c => c.id) : [],
);
const allSelected = computed(() => selectable.value.size > 0 && selectedRows.value.length === selectable.value.size);
const pages = computed(() =>
  Math.max(1, Math.ceil(filtered.value.length / 15)),
);
const visible = computed(() =>
  filtered.value.slice((page.value - 1) * 15, page.value * 15).map(c => {
    const details = caseBlockDetails(c);
    return details ? { c, block: details.block } : { c };
  }),
);
const displayedAssets = computed(() =>
  (book.value?.assets ?? []).filter((a) =>
    props.view === "cases"
        ? a.kind === "cases"
        : a.kind === "html" || a.kind === "evidence",
  ),
);
const assetLabels: Record<string, string> = {
  cases: "用例 Excel",
  defects: "缺陷 Excel",
  html: "执行报告 HTML",
  evidence: "证据包",
};
const caseFields = [
  "测试模块",
  "优先级",
  "前置条件",
  "操作步骤",
  "预期结果",
  "需求依据",
  "备注",
  "请求数据",
  "响应数据",
];
let version = 0;
let activeView = true,
  queuedFull = false,
  queuedActivity = false;
let loading = false;
const keys = new Map<string, string>();
function show(v: unknown): string {
  if (v == null) return "";
  if (Array.isArray(v)) return v.map(show).join("\n");
  return typeof v === "object" ? JSON.stringify(v, null, 2) : String(v);
}
function dataPlanText(value: unknown) {
  if (!Array.isArray(value) || !value.length) return "";
  return (value as DataRequirement[]).map(item => [item.key, dataPlanModes[item.mode], item.condition,
    ...(item.dataset ? [`数据集 ${item.dataset}`] : []),
    ...(item.api_capability ? [`接口能力 ${item.api_capability}`] : []),
    ...(item.expected_count ? [`应匹配 ${item.expected_count} 条`] : []),
    ...(item.share_read_only ? ["同批次只读共享"] : []),
    `准备 ${item.prepare}`, ...(item.mode === "select_or_create" ? [`备用创建 ${item.fallback_create}`] : []),
    `定位 ${item.locate}`, `核对 ${item.check_fields.join("、")}`, `清理 ${item.cleanup}`].join(" · ")).join("\n");
}
function blockReasonTitle(block: BlockExplanation) {
  return [
    "阻塞原因：" + block.summary.trim(),
    block.next.trim() ? "怎么继续：" + block.next.trim() : "",
  ].filter(Boolean).join("\n");
}
function batchName(n: number, number?: number) {
  return n > 0 ? "第 " + (number ?? batchNumbers.value.get(n) ?? n) + " 批"
    : n < 0 ? "第 " + -n + " 次提测" : "本轮提测";
}
function date(n: number) {
  return new Date(n).toLocaleString("zh-CN", {
    timeZone: "Asia/Shanghai",
    hour12: false,
  });
}
function selectAll() {
  selected.value = allSelected.value ? [] : [...selectable.value];
}
watch([filter, query, blockReasonQuery, resultFilter, prioritySort, () => selectedFeatureIds.value.join("\u0000")], () => {
  manualNotice.value = "";
  selected.value = [];
  page.value = 1;
});
watch(pages, n => { page.value = Math.min(page.value, n); });
watch(selectable, ids => {
  selected.value = selected.value.filter(id => ids.has(id));
});
watch(selected, ids => { if (ids.length) manualNotice.value = ""; });
async function load() {
  const request = ++version;
  loading = true;
  try {
    const data: CaseBook = props.space === "demo" ? demoCaseBook(props.ticket) : await api(url() + "/casework");
    if (request !== version) return;
    book.value = data;
    const availableFeatures = new Set((data.functionTree?.nodes ?? []).map((node) => node.featureId));
    if (selectedFeatureIds.value.some((id) => !availableFeatures.has(id))) {
      selectedFeatureIds.value = selectedFeatureIds.value.filter((id) => availableFeatures.has(id));
    }
    error.value = "";
    activity.value = data.activity;
  } catch (e) {
    if (request === version) error.value = (e as Error).message;
  } finally {
    if (request === version) {
      loading = false;
      drain();
    }
  }
}
async function submit(mode: Run["mode"], ids: string[]) {
  if (submitting.value) return;
  const scope = JSON.stringify([mode, [...ids].sort()]);
  const key = keys.get(scope) ?? createUuid();
  keys.set(scope, key);
  submitting.value = true;
  error.value = "";
  try {
    if (mode === "execute" && props.ticket.productId && !await checks.value?.check()) {
      preflightOpen.value = true;
      throw Error("请完成执行前检查");
    }
    if (props.space === "demo") {
      recordDemoBatch(props.ticket, mode, ids);
      selected.value = [];
      await load();
      return;
    }
    const run: Run = await api(url() + "/case-runs", "POST", {
      requestId: key,
      mode,
      caseIds: ids,
    });
    keys.delete(scope);
    selected.value = [];
    if (activity.value && active(run.status)) {
      if (!activity.value.runs.some((r) => r.id === run.id))
        activity.value.runs.unshift(run);
    } else {
      queuedActivity = true;
      drain();
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    submitting.value = false;
  }
}
function reload() {
  error.value = "";
  void load();
}
async function refreshActivity() {
  const request = ++version;
  loading = true;
  try {
    const fresh: Activity = await api(url() + "/casework/activity");
    if (request === version) {
      if (book.value?.activity?.revision !== fresh.revision) queuedFull = true;
      activity.value = fresh;
      error.value = "";
    }
  } catch (e) {
    if (request === version) error.value = (e as Error).message;
  } finally {
    if (request === version) {
      loading = false;
      drain();
    }
  }
}
function drain() {
  if (loading || !activeView) return;
  if (queuedFull) {
    queuedFull = queuedActivity = false;
    void load();
  } else if (queuedActivity) {
    queuedActivity = false;
    void refreshActivity();
  }
}
const activityUpdates = watch(
  () => [props.revisions.cases, props.revisions.runs, props.revisions.activity, props.revisions.questions],
  ([cases], [previousCases]) => {
    if (props.space === "demo") return;
    if (cases !== previousCases) queuedFull = true;
    else queuedActivity = true;
    drain();
  },
);
onActivated(activityUpdates.resume);
onDeactivated(activityUpdates.pause);
watch(changed, ()=> { if (props.space === "demo") reload(); });
watch(() => props.ticket.status, () => { if (props.space === "demo") reload(); });
function stored(event: StorageEvent) {
  if (props.space === "demo" && (event.key === null || event.key === ticketStorageKey(props.ticket.id))) reload();
}
onMounted(() => {
  if (props.space === "demo") window.addEventListener("storage", stored);
  void load();
});
onBeforeUnmount(() => {
  window.removeEventListener("storage", stored);
  activeView = false;
  version++;
});
</script>
<template>
  <section :class="view === 'cases' ? 'ticket-case-body' : 'ticket-card'" :aria-label="view === 'cases' ? '用例执行' : undefined">
    <h2 v-if="view !== 'cases'">{{ ticketSections[view] }}</h2>
    <div class="case-workspace">
    <p v-if="error" class="error" role="alert">
      {{ error }} <button class="text-btn" @click="reload">刷新</button>
    </p>
    <p v-if="!book && !error" class="muted" role="status">正在读取本单资料…</p>
    <template v-if="book">
      <template v-if="view === 'cases'">
        <div class="case-scope-bar">
          <div class="case-scopes" role="group" aria-label="用例范围">
            <button :aria-pressed="filter === 'all'" @click="filter = 'all'">全部用例 <span>{{ book.cases.length }}</span></button>
            <button :aria-pressed="filter === 'smoke'" @click="filter = 'smoke'">冒烟用例 <span>{{ smokeCount }}</span></button>
          </div>
          <div v-if="book.cases.length" class="case-utilities">
            <button v-if="!readOnly && preflightAvailable" class="case-utility"
              :aria-expanded="preflightOpen" aria-controls="case-preflight" @click="preflightOpen = !preflightOpen">
              <ShieldCheck :size="15" aria-hidden="true" />执行前检查
            </button>
            <button v-if="space === 'demo'" class="case-utility" @click="exportDemoRecords(ticket, book, 'cases')">
              <Download :size="15" aria-hidden="true" />导出用例
            </button>
            <a v-else class="case-utility" :href="'/api/' + url() + '/casework/export/cases'" download>
              <Download :size="15" aria-hidden="true" />导出用例
            </a>
          </div>
        </div>
        <p v-if="book.cases.length" class="field-help">自动执行顺序：冒烟用例全部通过后，剩余用例按 高 → 中 → 低 → 未标注 执行，同优先级保持列表顺序；手动或暂缓用例不进入自动批次。</p>
        <div v-if="!readOnly && preflightAvailable"
          v-show="preflightOpen" id="case-preflight">
          <PreflightPanel ref="checks" :space="space" :project-id="ticket.projectId" :product-id="ticket.productId"
            :agent-id="ticket.agentId" :environments="ticket.testEnvironments ?? []" />
        </div>
        <p v-for="run in activeSelections" :key="run.id" class="case-progress-summary" role="status">{{ runSummary(run) }}</p>
        <p v-if="book.cases.length && blockingNotice" class="notice" role="status">
          {{ blockingNotice }}
          <button v-if="!readOnly && !ticket.sourceTicketId && !ticket.reviewPreflightState" class="text-btn" @click="$emit('review')">查看用例评审</button>
        </p>
        <div v-if="!book.cases.length" class="case-list-empty">
          <p>这张提测单还没有生成用例。</p>
          <button v-if="!readOnly" class="btn small" :disabled="locked || submitting" @click="submit('design', [])">生成用例</button>
        </div>
        <template v-else>
          <section v-if="view === 'cases' && featureNodes.length" class="execution-function-panel" aria-label="按功能筛选执行">
            <header class="execution-function-head">
              <div>
                <h3>按功能筛选执行</h3>
                <p>可多选功能点，列表展示所选功能点关联用例的并集。</p>
              </div>
              <div v-if="selectedFeatureIds.length" class="execution-function-selection">
                <span>已选 {{ selectedFeatureIds.length }} 个功能点 · 关联 {{ selectedFeatureCaseCount }} 条用例</span>
                <button type="button" class="text-btn" @click="selectedFeatureIds = []">清除选择</button>
              </div>
            </header>
            <div class="execution-function-list" role="group" aria-label="多选功能点">
              <label v-for="node in featureNodes" :key="node.featureId" class="execution-function-option"
                :class="{ picked: selectedFeatureIds.includes(node.featureId), unavailable: !featureCaseCount(node) }">
                <input v-model="selectedFeatureIds" type="checkbox" :value="node.featureId" :disabled="!featureCaseCount(node)" />
                <span class="execution-function-copy">
                  <strong>{{ node.featurePoint }}</strong>
                  <span><code>{{ node.featureId }}</code><small>{{ featureCaseCount(node) }} 条用例</small></span>
                </span>
              </label>
            </div>
            <footer class="execution-function-foot">
              <p v-if="!selectedFeatureIds.length">未选择时显示全部用例；勾选多个功能点后会合并显示其关联用例。</p>
              <p v-else>已选 {{ selectedFeatureIds.length }} 个功能点，关联 {{ selectedFeatureCaseCount }} 条用例<template v-if="!readOnly">；当前筛选结果可自动执行 {{ featureExecutionIds.length }} 条。</template></p>
              <button v-if="selectedFeatureIds.length && !readOnly" type="button" class="btn primary small"
                :disabled="submitting || !featureExecutionIds.length"
                :title="executionLocked ? '当前有任务正在执行，请等待结束后再执行' : !featureExecutionIds.length ? '当前筛选结果没有可自动执行的用例' : '执行当前功能点、搜索、阻塞原因与状态筛选范围内可自动执行的用例'"
                @click="submit('execute', featureExecutionIds)">
                <Play :size="14" aria-hidden="true" />执行所选功能（{{ featureExecutionIds.length }}）
              </button>
            </footer>
          </section>
          <div class="case-list-tools case-execution-tools">
            <label class="search"><Search :size="16" aria-hidden="true" />
              <input v-model="query" type="search" aria-label="搜索执行用例" placeholder="搜索编号、标题、步骤或预期" />
            </label>
            <label class="search block-reason-search"><Filter :size="16" aria-hidden="true" />
              <input v-model="blockReasonQuery" type="search" aria-label="按阻塞原因模糊搜索" placeholder="按阻塞原因模糊搜索" />
            </label>
            <label class="case-select"><Filter :size="15" aria-hidden="true" />
              <select v-model="resultFilter" aria-label="筛选执行结果">
                <option value="">全部结果</option>
                <option v-for="s in resultOptions" :key="s" :value="s">{{ s }}</option>
              </select>
            </label>
            <label class="case-select"><ArrowUpDown :size="15" aria-hidden="true" />
              <select v-model="prioritySort" aria-label="用例优先级排序">
                <option value="default">默认顺序</option>
                <option value="high">优先级：高到低</option>
                <option value="low">优先级：低到高</option>
              </select>
            </label>
            <div v-if="!readOnly" class="case-bulk-actions">
              <button type="button" class="btn small" :disabled="submitting || savingManual || !selectedForPass.length"
                title="仅处理勾选的未通过、阻塞和待执行用例" @click="openManualDecision()">
                批量人工通过（{{ selectedForPass.length }}）
              </button>
              <button class="btn primary small" :disabled="submitting || savingManual || !executionIds.length"
                title="仅执行勾选的可自动执行用例" @click="submit('execute', executionIds)">
                <Play :size="14" aria-hidden="true" />执行所选（{{ executionIds.length }}）
              </button>
            </div>
          </div>
          <p v-if="manualNotice" class="case-manual-notice" role="status">{{ manualNotice }}</p>
          <table class="ticket-case-table" :class="{ 'read-only-case-table': readOnly }" aria-label="用例执行清单">
            <thead><tr>
              <th v-if="!readOnly" scope="col" class="case-check-cell">
                <label><input type="checkbox" :checked="allSelected" :indeterminate="selected.length > 0 && !allSelected"
                  aria-label="全选当前筛选范围内可操作的用例（含其他页）" title="全选当前筛选范围内可操作的用例（含其他页）"
                  :disabled="!selectable.size" @change="selectAll" />
                  <span>全选当前筛选范围（含其他页）</span></label>
              </th>
              <th scope="col">用例名称 / 编号</th><th scope="col" class="case-scope-cell">用例范围</th>
              <th scope="col" class="case-feature-cell">功能 / 模块</th>
              <th scope="col">优先级</th>
              <th scope="col" class="case-status-cell">执行状态</th><th v-if="showActionColumn" scope="col" class="case-action-cell">操作</th>
            </tr></thead>
            <tbody><tr v-for="{ c, block } in visible" :key="c.id" :class="{ picked: selected.includes(c.id) }">
              <td v-if="!readOnly" class="case-check-cell"><input v-model="selected" type="checkbox" :value="c.id"
                :aria-label="'选择用例 ' + c.id" :disabled="!selectable.has(c.id)" /></td>
              <td class="case-name-cell">
                <button class="case-title-button" :aria-label="'查看用例 ' + c.id + ' · ' + c.definition['用例标题']"
                  @click="detailId = c.id">{{ c.definition["用例标题"] }}<ChevronRight :size="14" aria-hidden="true" /></button>
                <code>{{ c.id }}</code>
                <div v-if="block" class="case-block-reason" :title="blockReasonTitle(block)">
                  <strong>阻塞原因</strong>
                  <p class="case-block-preview">{{ block.summary }}<template v-if="block.next"> <strong>怎么继续</strong> {{ block.next }}</template></p>
                </div>
              </td>
              <td class="case-scope-cell">
                <span class="case-kind" :class="{ smoke: c.smoke }">{{ c.smoke ? "冒烟" : "非冒烟" }}</span>
                <small v-if="c.manual" class="case-manual">需手动</small>
              </td>
              <td class="case-feature-cell"><div class="case-feature-content" :title="caseFeatureTitle(c)">
                <span v-for="feature in caseFeaturesFor(c)" :key="feature.id" class="case-feature-id">{{ feature.id }}</span>
                <span class="case-feature-name">{{ caseModule(c) || caseFeaturesFor(c).map((feature) => feature.name).join("、") || "未标注" }}</span>
              </div></td>
              <td class="case-priority-cell"><span class="priority-badge" :class="priorityClass(c.definition)">{{ priorityLabel(c.definition) }}</span></td>
              <td class="case-status-cell"><div class="case-badges">
                <span class="case-chip" :class="statusTone[statusOf(c)]">{{ statusOf(c) }}</span>
                <span v-if="manuallyPassed(c)" class="case-acceptance" :title="manualPassNote(c)">手动通过</span>
                <span v-else-if="accepted(c)" class="case-acceptance">人工放行</span>
              </div></td>
              <td v-if="showActionColumn" class="case-action-cell"><div class="case-row-actions">
                <button v-if="!readOnly && !c.manual" class="text-btn" :aria-label="'执行用例 ' + c.id"
                  :disabled="submitting || !canExecute(c)" @click="submit('execute', [c.id])">执行</button>
                <button v-if="reportDefect" type="button" class="text-btn" :aria-label="'登记缺陷 ' + c.id"
                  :disabled="submitting || locked || occupied.has(c.id)" @click="openManualDefect(c)">登记缺陷</button>
                <button v-if="!readOnly && manualAction(c)" type="button" class="text-btn" :aria-label="manualAction(c) + ' ' + c.id"
                  :disabled="submitting || locked || occupied.has(c.id)" @click="openManualDecision(c)">{{ manualAction(c) }}</button>
                <button v-if="!readOnly && !ticket.sourceTicketId" type="button" class="text-btn" :disabled="Boolean(smokeBusy) || caseEditingLocked"
                  :aria-label="(isSmoke(c.definition) ? '取消冒烟 ' : '标记冒烟 ') + c.id"
                  @click="toggleSmoke(c)">{{ isSmoke(c.definition) ? "取消冒烟" : "标记冒烟" }}</button>
              </div></td>
            </tr></tbody>
          </table>
          <div v-if="!filtered.length" class="case-list-empty" role="status">
            <p>{{ query || blockReasonQuery || resultFilter ? "没有符合筛选条件的用例" : "本单尚无冒烟用例" }}</p>
            <button v-if="query || blockReasonQuery || resultFilter" class="text-btn" @click="query = ''; blockReasonQuery = ''; resultFilter = ''">清除筛选</button>
          </div>
          <div class="case-list-footer">
            <span>共 {{ filtered.length }} 条<template v-if="selected.length"> · 已选 {{ selected.length }} 条</template></span>
            <div v-if="pages > 1" class="case-pages">
              <button class="btn small" :disabled="page === 1" @click="page--">上一页</button>
              <span>{{ page }} / {{ pages }}</span>
              <button class="btn small" :disabled="page === pages" @click="page++">下一页</button>
            </div>
          </div>
        </template>
        <Modal v-if="manualDecision" :wide="manualDecision.action === 'batch'"
          :title="manualDecision.action === 'batch' ? '批量人工通过' : manualDecision.action === 'pass' ? '人工通过' : '撤销人工通过'"
          @close="!savingManual && (manualDecision = undefined)">
          <form @submit.prevent="saveManualDecision">
            <div class="modal-body manual-decision-body">
              <template v-if="manualDecision.action === 'batch'">
                <p><strong>确认以下 {{ manualDecision.cases.length }} 条用例均已人工验证通过？</strong>
                  <span v-if="manualDecision.skipped"> 将跳过 {{ manualDecision.skipped }} 条已通过用例。</span>
                </p>
                <ul class="manual-batch-list" aria-label="本次人工通过的用例" tabindex="0">
                  <li v-for="item in manualDecision.cases" :key="item.code">
                    <span><code>{{ item.code }}</code>{{ item.title }}</span>
                    <span class="case-chip" :class="statusTone[item.status]">{{ item.status }}</span>
                  </li>
                </ul>
                <p class="muted">正式报告会将这些用例计入通过数。原执行记录和关联缺陷状态保持不变，可逐条撤销。</p>
              </template>
              <template v-else>
                <p><strong>{{ manualDecision.cases[0].code }} · {{ manualDecision.cases[0].title }}</strong></p>
                <p class="muted">{{ manualDecision.action === "pass" ? "确认这条用例已人工验证通过。正式报告会计入通过，并保留原执行记录。" : "撤销本次人工通过后，按当前执行结果和关联缺陷重新计算。" }}</p>
              </template>
              <label class="field">{{ manualDecision.action === 'batch' ? '统一备注（可选）' : '备注（可选）' }}
                <textarea v-model="manualRemark" maxlength="2000" rows="3" placeholder="填写验证或撤销依据" />
              </label>
              <p v-if="manualError" class="error" role="alert">{{ manualError }}</p>
            </div>
            <footer class="modal-foot">
              <button type="button" class="btn" :disabled="savingManual" @click="manualDecision = undefined">取消</button>
              <button class="btn primary" :disabled="savingManual">{{ savingManual ? "提交中…" : manualDecision.action === 'batch' ? '确认通过（' + manualDecision.cases.length + '）' : "确认" }}</button>
            </footer>
          </form>
        </Modal>
        <Modal v-if="detail" title="用例详情" wide @close="detailId = ''">
          <div class="modal-body case-detail">
            <code>{{ detail.id }}</code>
            <h3>{{ detail.definition["用例标题"] }}</h3>
            <div class="case-badges">
              <span class="case-kind" :class="{ smoke: detail.smoke }">{{ detail.smoke ? "冒烟" : "非冒烟" }}</span>
              <span v-if="detail.manual" class="case-kind">需手动</span>
              <span class="case-chip" :class="statusTone[statusOf(detail)]">{{ statusOf(detail) }}</span>
              <span v-if="manuallyPassed(detail)" class="case-acceptance">手动通过</span>
              <span v-else-if="accepted(detail)" class="case-acceptance">人工放行</span>
            </div>
            <button v-if="reportDefect" type="button" class="btn small manual-defect-trigger"
              :disabled="submitting || savingManual || locked || occupied.has(detail.id)" @click="openManualDefect(detail)">登记缺陷</button>
            <dl v-if="liveDetail || detail.outcome || detail.preparation" class="case-fields">
              <template v-if="detail.preparation?.state === 'ready'">
                <dt>数据准备</dt><dd>已核验，可执行。{{ detail.preparation.reason }}</dd>
              </template>
              <template v-else-if="preparationFeedback">
                <dt>当前数据缺项</dt><dd><BlockReason :explanation="preparationFeedback" /></dd>
              </template>
              <template v-if="liveDetail && liveFeedback">
                <dt>本轮执行</dt><dd>{{ liveDetail.status }} {{ liveFeedback.actual }}</dd>
                <template v-if="liveFeedback.block">
                  <dt>阻塞原因</dt><dd><BlockReason :explanation="liveFeedback.block" show-original /></dd>
                </template>
                <template v-else-if="liveFeedback.reason">
                  <dt>原因</dt><dd>{{ liveFeedback.reason }}</dd>
                </template>
              </template>
              <template v-if="detail.outcome && previousFeedback">
                <dt>{{ liveDetail || detail.preparation ? "上次执行" : "最近执行" }}</dt>
                <dd>{{ detail.outcome.status }} {{ previousFeedback.actual }}</dd>
                <template v-if="previousFeedback.block">
                  <dt>{{ liveDetail || detail.preparation ? "上次阻塞原因" : "阻塞原因" }}</dt>
                  <dd><BlockReason :explanation="previousFeedback.block" show-original /></dd>
                </template>
                <template v-else-if="previousFeedback.reason">
                  <dt>{{ liveDetail ? "上次原因" : "原因" }}</dt><dd>{{ previousFeedback.reason }}</dd>
                </template>
                <template v-if="show(detail.outcome.evidence)"><dt>执行证据</dt><dd>{{ show(detail.outcome.evidence) }}</dd></template>
                <template v-if="detail.outcome.execution_source === 'approved-script'"><dt>执行方式</dt><dd>已审核脚本</dd></template>
                <template v-if="detail.outcome.data_bindings?.length">
                  <dt>本批测试数据</dt><dd><div v-for="binding in detail.outcome.data_bindings" :key="binding.key + '/' + binding.environment_id">
                    {{ binding.key }} · 环境 #{{ binding.environment_id }} · 记录 {{ binding.record_id }}
                    <small>{{ Object.entries(binding.observed).map(([field, value]) => `${field} ${show(value)}`).join(' · ') }}</small>
                    <small v-if="binding.cleanup_result">{{ binding.cleanup_result }}</small>
                  </div></dd>
                </template>
                <template v-if="detail.outcome.manualAcceptance">
                  <dt>人工放行</dt><dd>{{ detail.outcome.manualAcceptance.reason }}<br />
                    {{ date(detail.outcome.manualAcceptance.recordedAt) }} · {{ detail.outcome.manualAcceptance.runId }}</dd>
                </template>
              </template>
            </dl>
            <dl class="case-fields"><template v-for="k in caseFields" :key="k">
              <template v-if="k === '备注' && manuallyPassed(detail)">
                <dt>备注</dt><dd>{{ [show(detail.definition[k]), manualPassNote(detail), ...detail.manualPass!.map(pass => [pass.issue ? pass.remark : pass.actor, date(pass.at)].filter(Boolean).join(' · '))].filter(Boolean).join('\n') }}</dd>
              </template>
              <template v-else-if="show(detail.definition[k])"><dt>{{ k }}</dt><dd>{{ show(detail.definition[k]) }}</dd></template>
            </template></dl>
            <dl v-if="dataPlanText(detail.definition['测试数据方案'])" class="case-fields">
              <dt>测试数据方案</dt><dd>{{ dataPlanText(detail.definition['测试数据方案']) }}</dd>
            </dl>
          </div>
        </Modal>
        <ManualDefectModal v-if="manualDefectCase" :space="space" :ticket="ticket" :case-row="manualDefectCase"
          @close="manualDefectCase = undefined" @created="manualDefectCreated" />
        <p v-if="book.runs.length" class="field-help" role="status">
          最近用例任务 · 第 {{ batchNumbers.get(book.runs[0].id) ?? book.runs[0].number }} 批 ·
          {{
            book.runs[0].mode === "design"
              ? "生成用例"
              : "执行 " + book.runs[0].caseIds.length + " 条用例"
          }}
          · {{ states[book.runs[0].status] }}
        </p>
      </template>
      <template v-else>
        <p v-if="reportError" class="error" role="alert">{{ reportError }}</p>
        <h4>用例执行批次</h4>
        <p v-if="!currentRuns.length" class="muted">尚未单独生成或执行用例。</p>
        <div v-for="r in currentRuns" :key="r.id" class="batch-entry">
          <details class="case-card">
            <summary>
              <template v-if="r.scopeLabel">{{ r.scopeLabel }} · </template>第 {{ batchNumbers.get(r.id) ?? r.number }} 批 ·
              {{
                r.mode === "design"
                  ? "生成用例"
                  : "执行 " + r.caseIds.length + " 条用例"
              }}
              · {{ states[r.status] }}<small>{{ date(r.created) }}</small>
            </summary>
            <p v-if="r.caseIds.length">{{ r.caseIds.join("、") }}</p>
            <p>{{ r.note }}</p>
            <div v-for="o in r.outcomes" :key="o.case_id" class="case-history">
              <b>{{ o.case_id }} · {{ o.status }}</b>
              <p>{{ o.actual_result || o.reason }}</p>
              <p
                v-if="o.reason && o.actual_result && o.reason !== o.actual_result"
              >
                {{ o.reason }}
              </p>
              <small>{{ show(o.evidence) }}</small>
            </div>
          </details>
          <button v-if="r.mode === 'execute' && !active(r.status) && selectedReportRefs.has('b' + r.id)"
            class="btn small" type="button" :aria-label="'查看报告 · ' + batchName(r.id, r.number)"
            @click="$emit('viewReport', 'b' + r.id)">查看报告</button>
        </div>
        <template v-if="primaryReports.length || attemptsWithoutReport.length">
          <h4>提测执行批次</h4>
          <div v-for="report in primaryReports" :key="report.ref" class="batch-entry">
            <details class="case-card">
              <summary>
                {{ report.label }} · {{ states[report.status] }}
                <small v-if="report.finished">{{ date(report.finished) }}</small>
              </summary>
              <p>{{ report.note }}</p>
              <p v-if="report.runId"><code>{{ report.runId }}</code></p>
              <div v-if="space === 'team'" class="case-assets">
                <a v-for="kind in report.files" :key="kind" class="text-btn"
                  :href="reportFileUrl(ticket.id, report.ref, kind, true)" download>{{ fileTypes[kind][1] }}</a>
              </div>
            </details>
            <button class="btn small" type="button" :aria-label="'查看报告 · ' + report.label"
              @click="$emit('viewReport', report.ref)">查看报告</button>
          </div>
          <details v-for="a in attemptsWithoutReport" :key="a.number" class="case-card">
            <summary>
              第 {{ a.number }} 次提测 · {{ states[a.status]
              }}<small>{{ date(a.finished) }}</small>
            </summary>
            <p>{{ a.result?.note }}</p>
            <div class="case-assets">
              <a
                v-for="k in a.result?.files || []"
                :key="k"
                class="text-btn"
                :href="
                  '/api/files/' +
                  ticket.id +
                  '/' +
                  k +
                  '?download=true&attempt=' +
                  a.number
                "
                download
                >{{ fileTypes[k][1] }}</a
              >
            </div>
          </details></template
        >
      </template>
      <div v-if="displayedAssets.length" class="case-assets">
        <a
          v-for="a in displayedAssets"
          :key="a.batch + '-' + a.kind"
          class="text-btn"
          :href="'/api/' + url() + '/casework/files/' + a.batch + '/' + a.kind"
          download
          >{{ batchName(a.batch, a.number) }} · {{ assetLabels[a.kind] }}</a
        >
      </div>
    </template>
    </div>
  </section>
  <ExecutionHistory v-if="view === 'runs'" :ticket="historyTicket" :batches="currentRuns" :attempts="book?.attempts" :team="space === 'team'" />
</template>
<style scoped>
.case-progress-summary {
  margin: 0 0 10px;
  padding: 9px 12px;
  border-radius: 6px;
  background: #f5f3fb;
  color: #54469b;
  font-size: 13px;
}
</style>
