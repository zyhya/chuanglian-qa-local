<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { Bug, ListChecks, RefreshCw } from "lucide-vue-next";
import { api } from "./api";
import type { Catalog } from "./catalog";
import IssueTracking from "./IssueTracking.vue";
import TicketCases from "./TicketCases.vue";
import { formatId, type Space, type Ticket, type TicketRow } from "./tickets";

type Kind = "case-list" | "defect-list";
type Option = Pick<TicketRow, "id" | "title" | "version" | "project" | "status">;

const props = defineProps<{
  kind: Kind;
  space: Space;
  catalog: Catalog;
  revisions: Record<string, string>;
  selectedId: number;
  ticket?: Ticket;
  demoTickets?: Ticket[];
}>();
const emit = defineEmits<{ select: [id: number] }>();

const remote = ref<Option[]>([]);
const loading = ref(false);
const error = ref("");
let sequence = 0;

const title = computed(() => props.kind === "case-list" ? "用例列表" : "缺陷列表");
const description = computed(() => props.kind === "case-list"
  ? "按提测单查看测试用例，入口的操作与提测单内保持一致。"
  : "按提测单查看缺陷记录，入口的操作与提测单内保持一致。");
const emptyText = computed(() => props.kind === "case-list"
  ? "选择提测单后查询该提测单的测试用例。"
  : "选择提测单后查询该提测单的缺陷记录。");
const options = computed<Option[]>(() => {
  const source: Option[] = props.space === "demo"
    ? (props.demoTickets ?? []).map(ticket => ({
        id: ticket.id, title: ticket.title, version: ticket.version,
        project: ticket.project, status: ticket.status,
      }))
    : remote.value;
  const byId = new Map(source.map(item => [item.id, item]));
  if (props.ticket && !byId.has(props.ticket.id)) {
    byId.set(props.ticket.id, {
      id: props.ticket.id, title: props.ticket.title, version: props.ticket.version,
      project: props.ticket.project, status: props.ticket.status,
    });
  }
  return [...byId.values()];
});

async function loadOptions() {
  if (props.space === "demo") {
    loading.value = false;
    error.value = "";
    return;
  }
  const current = ++sequence;
  loading.value = true;
  error.value = "";
  try {
    const rows: Option[] = [];
    for (let page = 1; page <= 10; page++) {
      const data = await api(`tickets?page=${page}&size=100`) as { items: Option[]; total: number };
      if (current !== sequence) return;
      rows.push(...data.items);
      if (rows.length >= data.total || data.items.length < 100) break;
    }
    remote.value = rows;
  } catch (e) {
    if (current === sequence) error.value = (e as Error).message;
  } finally {
    if (current === sequence) loading.value = false;
  }
}

function choose(event: Event) {
  emit("select", Number((event.target as HTMLSelectElement).value) || 0);
}

watch(
  [() => props.space, () => props.revisions.list, () => props.demoTickets?.length],
  loadOptions,
  { immediate: true },
);
</script>

<template>
  <section class="standalone-ticket-resource">
    <div class="ticket-card standalone-resource-head">
      <div class="standalone-resource-title">
        <span class="panel-icon"><component :is="kind === 'case-list' ? ListChecks : Bug" :size="19" /></span>
        <div><h1>{{ title }}</h1><p>{{ description }}</p></div>
      </div>
      <div class="standalone-resource-tools">
        <label class="field standalone-ticket-select">提测单
          <select :value="selectedId || ''" :disabled="loading && space !== 'demo'" aria-label="选择提测单" @change="choose">
            <option value="">请选择提测单</option>
            <option v-for="item in options" :key="item.id" :value="item.id">
              {{ formatId(item.id) }} · {{ item.title }}{{ item.version ? ' · ' + item.version : '' }}
            </option>
          </select>
        </label>
        <button class="btn small" type="button" :disabled="loading || space === 'demo'" @click="loadOptions">
          <RefreshCw :size="14" :class="{ spin: loading }" aria-hidden="true" />刷新提测单
        </button>
      </div>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-if="!selectedId" class="ticket-card standalone-empty">
      <span><component :is="kind === 'case-list' ? ListChecks : Bug" :size="26" aria-hidden="true" /></span>
      <h3>{{ emptyText }}</h3>
      <p>默认不加载业务数据。选择上方提测单后，仅查询当前提测单的内容。</p>
    </div>
    <div v-else-if="!ticket" class="ticket-card standalone-empty" role="status">
      <span><RefreshCw :size="22" class="spin" aria-hidden="true" /></span>
      <h3>正在读取 {{ formatId(selectedId) }}…</h3>
    </div>
    <TicketCases v-else-if="kind === 'case-list'" :key="`${space}-${ticket.id}-cases`"
      :space="space" :ticket="ticket" :catalog="catalog" :revisions="revisions"
      :can-report-defect="true" />
    <IssueTracking v-else :key="`${space}-${ticket.id}-defects`"
      :space="space" :ticket="ticket" :catalog="catalog"
      :revision="[revisions.runs, revisions.cases, revisions.activity].join('/')" />
  </section>
</template>

<style scoped>
.standalone-ticket-resource { display: grid; gap: 16px; }
.standalone-resource-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 18px; flex-wrap: wrap; }
.standalone-resource-title { display: flex; align-items: flex-start; gap: 11px; min-width: 0; }
.standalone-resource-title h1 { margin: 0; font-size: 21px; }
.standalone-resource-title p { margin: 5px 0 0; color: var(--secondary); }
.standalone-resource-tools { display: flex; align-items: flex-end; gap: 8px; flex-wrap: wrap; min-width: min(100%, 480px); }
.standalone-ticket-select { flex: 1 1 330px; margin: 0; min-width: 0; }
.standalone-ticket-select select { width: 100%; }
.standalone-empty { display: grid; place-items: center; gap: 6px; text-align: center; padding: 54px 20px; color: var(--secondary); }
.standalone-empty > span { display: grid; place-items: center; width: 52px; height: 52px; border-radius: 14px; background: #f1eefb; color: #6554a3; }
.standalone-empty h3 { margin: 8px 0 0; color: var(--ink); }
.standalone-empty p { margin: 0; }
.spin { animation: standalone-spin 1.2s linear infinite; }
@keyframes standalone-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .spin { animation: none; } }
@media (max-width: 760px) {
  .standalone-resource-tools { min-width: 0; width: 100%; }
  .standalone-ticket-select { flex-basis: 100%; }
}
</style>
