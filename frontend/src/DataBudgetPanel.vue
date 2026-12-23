<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import { api } from "./api";

type Item = {
  id: string; case: string; key: string; mode: string; maximum: number | null;
  inventory?: { required: number; found: number };
  caseTitle?: string; dataNeed?: string; dataMethod?: string;
};
type Operation = {
  id: string; item: string; request_key: string; reserved: number; created: number | null;
  verified: number | null; state: string; started: number; updated: number;
};
type Plan = {
  id: string; attempt: string; items: Item[]; ceiling: number | null; state: string; created: number;
  reviewer: string | null; reviewed: number | null; operations: Operation[];
  observations: { item: string; required: number; found: number; checked: number }[];
};
type Response = { automaticLimit: number; allocated: number; plans: Plan[] };
type ItemFilter = "todo" | "existing" | "all";
type Tone = "positive" | "active" | "warning" | "muted" | "negative";

const props = defineProps<{ ticketId: number; demo?: boolean; readOnly?: boolean }>();
const data = ref<Response | null>(null);
const error = ref("");
const amounts = ref<Record<string, number>>({});
const busy = ref(false);
const reconciliation = ref<Record<string, { created: number; verified: number; note: string }>>({});
const planTabs = ref<Record<string, ItemFilter>>({});
const queries = ref<Record<string, string>>({});

const operationLabels: Record<string, string> = {
  reserved: "写入中", submitted: "已提交，待回查", unknown: "结果待核实",
  reconcile: "待人工核对", verified: "已回查",
};
const planLabels: Record<string, string> = {
    pending: "等待批准新增上限", approved: "预算已批准", deferred: "已暂缓",
    finished: "本轮创建已结束", interrupted: "已中断，需核对已提交数量",
};
const modeLabels: Record<string, string> = {
  create: "创建专用数据", select_or_create: "优先复用已有数据，不足时补齐",
  select: "仅查找复用", absent: "仅核查不存在",
};

function time(value: number | null) {
  return value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—";
}
function beginReconcile(op: Operation) {
  reconciliation.value[op.id] = { created: op.created ?? 0, verified: op.verified ?? 0, note: "" };
}
async function saveReconcile(plan: Plan, op: Operation) {
  const form = reconciliation.value[op.id];
  if (!form || !Number.isInteger(form.created) || !Number.isInteger(form.verified) || form.verified < 0 ||
    form.created < form.verified || form.created > op.reserved || !form.note.trim()) {
    error.value = "请核对数量并填写业务回查依据"; return;
  }
  if (!window.confirm("确认已在业务系统核实本次写入结果？")) return;
  busy.value = true;
  try {
    await api("tickets/" + props.ticketId + "/data-budgets/" + plan.id + "/operations/" + op.id + "/reconcile", "POST", form);
    delete reconciliation.value[op.id];
    await refresh();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

let timer: ReturnType<typeof setInterval> | undefined;
let generation = 0;
async function refresh() {
  if (props.demo) {
    const stored = localStorage.getItem("demo-budget:" + props.ticketId);
    const state = stored === "approved" || stored === "deferred" ? stored : "pending";
    data.value = {
      automaticLimit: 100, allocated: 0, plans: [{
        id: "demo", attempt: "示例", created: Date.now(), state,
        ceiling: state === "approved" ? 200 : null, reviewer: null, reviewed: null,
        operations: [], observations: [],
        items: [{
          id: "DEMO-001:leads", case: "DEMO-001", key: "leads", mode: "select_or_create", maximum: 200,
          inventory: { required: 1000, found: 800 },
          caseTitle: "导出线索列表并核对筛选结果",
          dataNeed: "需要 1000 条符合条件的线索，已有 800 条可复用，还缺 200 条",
          dataMethod: "优先复用已有线索，不足时创建本轮专用线索并逐项回查",
        }],
      }],
    };
    amounts.value.demo = 200;
    return;
  }
  const token = ++generation;
  try {
    const result: Response = await api("tickets/" + props.ticketId + "/data-budgets");
    if (token !== generation) return;
    data.value = result;
    error.value = "";
    for (const plan of result.plans)
      if (!(plan.id in amounts.value))
        amounts.value[plan.id] = plan.items.reduce((total, item) => total + (item.maximum ?? 0), 0) || result.automaticLimit || 1;
  } catch (e) {
    if (token === generation) error.value = (e as Error).message;
  }
}

async function decide(plan: Plan, decision: "approve" | "defer") {
  const ceiling = amounts.value[plan.id];
  if (decision === "approve" && (!Number.isInteger(ceiling) || ceiling < 1 || ceiling > 1000000)) {
    error.value = "请输入 1 至 1000000 的整数"; return;
  }
  if (!window.confirm(decision === "approve" ? "批准本计划最多新增 " + ceiling + " 条数据？" : "暂缓本次数据创建？")) return;
  if (props.demo) {
    localStorage.setItem("demo-budget:" + props.ticketId, decision === "approve" ? "approved" : "deferred");
    await refresh();
    return;
  }
  busy.value = true;
  try {
    await api("tickets/" + props.ticketId + "/data-budgets/" + plan.id + "/decision", "POST",
      { decision, ...(decision === "approve" ? { ceiling } : {}) });
    await refresh();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

function itemOperations(plan: Plan, item: Item) {
  return plan.operations.filter((operation) => operation.item === item.id);
}
function latestOperation(plan: Plan, item: Item) {
  return itemOperations(plan, item).at(-1);
}
function isSettled(plan: Plan, item: Item) {
  const latest = latestOperation(plan, item);
  return latest ? latest.state === "verified" : item.maximum === 0;
}
function itemStatus(plan: Plan, item: Item): { label: string; tone: Tone } {
  const latest = latestOperation(plan, item);
  if (latest) {
    if (latest.state === "verified") return { label: "已回查完成", tone: "positive" };
    if (latest.state === "reserved") return { label: "正在写入数据", tone: "active" };
    if (latest.state === "submitted") return { label: "已写入，待回查", tone: "warning" };
    return { label: operationLabels[latest.state] || "待核实", tone: "warning" };
  }
  if (item.maximum === 0) return { label: "已有足够样本", tone: "positive" };
  if (item.maximum !== null && item.maximum > 0) return { label: "需补齐 " + item.maximum + " 条", tone: "warning" };
  if (plan.state === "pending") return { label: "等待预算批准", tone: "warning" };
  if (!item.inventory) return { label: plan.state === "approved" ? "核验后按缺口补齐" : "尚未核验", tone: plan.state === "approved" ? "active" : "muted" };
  return { label: "待核验", tone: "muted" };
}
function operationProgress(op: Operation) {
  if (op.verified !== null) return "已回查 " + op.verified + " / 预留 " + op.reserved;
  if (op.created !== null) return "已创建 " + op.created + " / 预留 " + op.reserved;
  return "已预留 " + op.reserved + " 条";
}
function newAmount(plan: Plan, item: Item) {
  if (item.maximum === 0) return "无需新增";
  if (item.maximum !== null) return item.maximum + " 条以内";
  return plan.state === "pending" ? "待批准上限" : "按实际缺口";
}
function needText(item: Item) {
  return item.dataNeed || item.dataMethod || "按数据项 " + item.key + " 的已评审方案准备";
}
function planStats(plan: Plan) {
  const existing = plan.items.filter((item) => item.maximum === 0).length;
  const verified = plan.operations.reduce((total, operation) => total + (operation.verified ?? 0), 0);
  const created = plan.operations.reduce((total, operation) => total + (operation.created ?? 0), 0);
  const reserved = plan.operations.reduce((total, operation) => total + operation.reserved, 0);
  return {
    total: plan.items.length, existing, pending: plan.items.length - existing,
    verified, created, reserved,
  };
}
function planProgress(plan: Plan) {
  const stats = planStats(plan);
  if (!plan.ceiling) return 0;
  return Math.min(100, Math.round(stats.verified / plan.ceiling * 100));
}
function planState(plan: Plan) {
  if (plan.state !== "approved") return planLabels[plan.state] || plan.state;
  if (plan.operations.some((operation) => operation.state !== "verified")) return "预算已批准 · 测试中按需创建";
  if (plan.operations.length) return "预算已批准 · 写入已回查";
  return "预算已批准 · 执行到用例时创建";
}
function matchesQuery(plan: Plan, item: Item, term: string) {
  if (!term) return true;
  return [item.case, item.caseTitle, item.key, item.dataNeed, item.dataMethod, itemStatus(plan, item).label]
    .some((value) => String(value || "").toLocaleLowerCase().includes(term));
}
function itemRank(plan: Plan, item: Item) {
  const latest = latestOperation(plan, item);
  if (latest && latest.state !== "verified") return 0;
  if (latest?.state === "verified") return 5;
  if (!item.inventory) return 1;
  if (item.maximum !== null && item.maximum > 0) return 2;
  return 3;
}
function visibleItems(plan: Plan) {
  const tab = planTabs.value[plan.id] || "todo";
  const term = (queries.value[plan.id] || "").trim().toLocaleLowerCase();
  return plan.items
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => tab === "all" || (tab === "existing" ? item.maximum === 0 : !isSettled(plan, item)))
    .filter(({ item }) => matchesQuery(plan, item, term))
    .sort((left, right) => itemRank(plan, left.item) - itemRank(plan, right.item) || left.index - right.index)
    .map(({ item }) => item);
}
function tabCount(plan: Plan, tab: ItemFilter) {
  if (tab === "all") return plan.items.length;
  if (tab === "existing") return plan.items.filter((item) => item.maximum === 0).length;
  return plan.items.filter((item) => !isSettled(plan, item)).length;
}
function operationItem(plan: Plan, operation: Operation) {
  return plan.items.find((item) => item.id === operation.item);
}

onMounted(() => {
  void refresh();
  timer = setInterval(() => {
    if (data.value?.plans.some((plan) => plan.state === "pending" || plan.state === "approved")) void refresh();
  }, 5000);
});
onUnmounted(() => { generation++; if (timer) clearInterval(timer); });
watch(() => props.ticketId, () => {
  generation++; data.value = null; amounts.value = {}; planTabs.value = {}; queries.value = {};
  void refresh();
});
</script>

<template>
  <section v-if="data?.plans.length || error" class="ticket-card budget-panel">
    <div class="budget-head">
      <div>
        <h2>数据创建计划与流水</h2>
        <p class="budget-intro">单个数据项不超过 {{ data?.automaticLimit ?? 100 }} 条时直接随用例执行创建；大批量数据需确认后放行。本单已使用或预留 {{ data?.allocated ?? 0 }} 条，列表只展示测试数据，不展示账号凭据。</p>
      </div>
      <button class="btn small" type="button" @click="refresh">刷新</button>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <template v-if="data">
      <p v-if="demo" class="muted">示例数据，操作仅在本机演示。</p>
      <details v-for="plan in data.plans" :key="plan.id" class="budget-plan"
        :open="plan.state === 'pending' || plan.state === 'approved'">
        <summary>
          <span class="budget-plan-title">
            <strong>{{ planState(plan) }}</strong>
            <small>{{ time(plan.created) }} · {{ plan.items.length }} 个数据项</small>
          </span>
          <span class="budget-plan-meta">
            <span>新增上限 <b>{{ plan.ceiling ?? "未设置" }}</b></span>
            <span>已回查 <b>{{ planStats(plan).verified }}</b></span>
          </span>
        </summary>
        <div class="budget-plan-body">
          <div class="budget-overview" aria-label="本计划摘要">
            <div class="budget-metric">
              <span>待补齐或核验</span><strong>{{ planStats(plan).pending }}</strong>
              <small>共 {{ planStats(plan).total }} 个数据项</small>
            </div>
            <div class="budget-metric positive">
              <span>已有足够样本</span><strong>{{ planStats(plan).existing }}</strong>
              <small>执行时核验到已有样本，登记为复用</small>
            </div>
            <div class="budget-metric">
              <span>本轮已创建</span><strong>{{ planStats(plan).created }}</strong>
              <small>已预留 {{ planStats(plan).reserved }} 条</small>
            </div>
            <div class="budget-metric">
              <span>已回查确认</span><strong>{{ planStats(plan).verified }}</strong>
              <small>{{ plan.ceiling ? "批准上限 " + plan.ceiling + " 条" : "等待批准上限" }}</small>
            </div>
          </div>

          <div v-if="plan.state === 'approved'" class="budget-progress" role="status">
            <div><strong>新增数据回查进度</strong><span>{{ planStats(plan).verified }} / {{ plan.ceiling }} 条</span></div>
            <progress :value="planProgress(plan)" max="100" aria-label="新增数据回查进度" />
          </div>
          <div v-if="plan.state === 'pending' && !readOnly" class="budget-actions budget-approval">
            <label>本次批准新增上限 <input v-model.number="amounts[plan.id]" type="number" min="1" max="1000000" /></label>
            <button class="btn primary small" :disabled="busy" @click="decide(plan,'approve')">批准新增</button>
            <button class="btn small" :disabled="busy" @click="decide(plan,'defer')">暂缓</button>
            <small>“待补齐或核验”的数量尚未确定逐项上限，请按本批可接受的最大新增总量批准。</small>
          </div>
          <p v-if="plan.reviewer" class="budget-review">审批账号 {{ plan.reviewer }} · {{ time(plan.reviewed) }}</p>

          <div class="budget-toolbar">
            <div class="budget-tabs" role="group" aria-label="筛选数据项">
              <button type="button" :aria-pressed="(planTabs[plan.id] || 'todo') === 'todo'" @click="planTabs[plan.id] = 'todo'">
                待补齐或核验（{{ tabCount(plan, "todo") }}）
              </button>
              <button type="button" :aria-pressed="(planTabs[plan.id] || 'todo') === 'existing'" @click="planTabs[plan.id] = 'existing'">
                已有足够样本（{{ tabCount(plan, "existing") }}）
              </button>
              <button type="button" :aria-pressed="(planTabs[plan.id] || 'todo') === 'all'" @click="planTabs[plan.id] = 'all'">
                全部数据项（{{ tabCount(plan, "all") }}）
              </button>
            </div>
            <label class="budget-search">搜索
              <input v-model="queries[plan.id]" type="search" placeholder="用例、编号或数据要求" />
            </label>
          </div>

          <div v-if="visibleItems(plan).length" class="budget-table">
            <table class="budget-items-table">
              <thead><tr><th>关联用例</th><th>测试所需数据</th><th>已有样本</th><th>本轮新增</th><th>当前状态</th></tr></thead>
              <tbody>
                <tr v-for="item in visibleItems(plan)" :key="item.id">
                  <td class="budget-case-cell">
                    <strong>{{ item.caseTitle || item.case }}</strong>
                    <small><code>{{ item.case }}</code> · {{ modeLabels[item.mode] || item.mode }}</small>
                  </td>
                  <td class="budget-need-cell">
                    <span>{{ needText(item) }}</span>
                    <small v-if="item.dataMethod && item.dataMethod !== item.dataNeed">{{ item.dataMethod }}</small>
                  </td>
                  <td>
                    <template v-if="item.inventory"><strong>{{ item.inventory.found }}</strong> / {{ item.inventory.required }} 条</template>
                    <span v-else class="muted">尚未核验</span>
                  </td>
                  <td>{{ newAmount(plan, item) }}</td>
                  <td>
                    <span class="budget-status" :class="itemStatus(plan, item).tone">{{ itemStatus(plan, item).label }}</span>
                    <small v-if="latestOperation(plan, item)">{{ operationProgress(latestOperation(plan, item)!) }}</small>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="budget-empty-note" role="status">
            {{ queries[plan.id] ? "没有符合搜索条件的数据项。" : (planTabs[plan.id] === "existing" ? "暂无已找到足够样本的数据项。" : "当前没有待补齐或待核验的数据项。") }}
          </p>

          <div class="budget-section-head">
            <h3>受控写入流水</h3>
            <small>只记录通过平台启动器实际预留、创建和回查的数据。</small>
          </div>
          <p v-if="!plan.operations.length" class="budget-empty-note">
            {{ plan.state === "pending" ? "预算尚未批准，平台不会创建数据。" : "当前尚无受控写入记录。已有样本会在执行到对应用例时核验并登记为复用。" }}
          </p>
          <div v-else class="budget-table">
            <table class="budget-operations-table">
              <thead><tr><th>时间</th><th>数据项</th><th>预留</th><th>已创建</th><th>已回查</th><th>状态</th><th>操作</th></tr></thead>
              <tbody>
                <tr v-for="op in plan.operations" :key="op.id">
                  <td>{{ time(op.started) }}</td>
                  <td class="budget-case-cell">
                    <strong>{{ operationItem(plan, op)?.caseTitle || op.item }}</strong>
                    <small>{{ operationItem(plan, op)?.dataNeed || op.item }}</small>
                  </td>
                  <td>{{ op.reserved }}</td><td>{{ op.created ?? "待核实" }}</td><td>{{ op.verified ?? "待核实" }}</td>
                  <td><span class="budget-status" :class="op.state === 'verified' ? 'positive' : 'warning'">{{ operationLabels[op.state] || op.state }}</span></td>
                  <td><button v-if="!readOnly && (plan.state === 'finished' || plan.state === 'interrupted') && op.state !== 'verified'"
                    class="btn small" type="button" @click="beginReconcile(op)">人工回查</button></td>
                </tr>
              </tbody>
            </table>
          </div>
          <template v-for="op in plan.operations" :key="'form-' + op.id">
            <form v-if="reconciliation[op.id]" class="budget-actions budget-reconcile" @submit.prevent="saveReconcile(plan, op)">
              <label>实际创建 <input v-model.number="reconciliation[op.id].created" type="number" min="0" :max="op.reserved" /></label>
              <label>已回查 <input v-model.number="reconciliation[op.id].verified" type="number" min="0" :max="op.reserved" /></label>
              <label>业务回查依据 <input v-model="reconciliation[op.id].note" maxlength="2000" placeholder="填写核对来源和结果" /></label>
              <button class="btn primary small" :disabled="busy">保存回查</button>
              <button type="button" class="btn small" @click="delete reconciliation[op.id]">取消</button>
            </form>
          </template>
        </div>
      </details>
    </template>
  </section>
</template>

<style scoped>
.budget-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.budget-head h2 { margin: 0 0 4px; font-size: 17px; }
.budget-intro { margin: 0; color: var(--secondary); font-size: 13px; line-height: 1.55; }
.budget-plan { margin-top: 12px; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: var(--surface); }
.budget-plan > summary { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; padding: 12px 14px; cursor: pointer; list-style: none; background: var(--ground); }
.budget-plan > summary::-webkit-details-marker { display: none; }
.budget-plan[open] > summary { border-bottom: 1px solid var(--line); }
.budget-plan-title, .budget-plan-meta { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 10px; }
.budget-plan-title strong { font-size: 14px; }
.budget-plan-title small, .budget-plan-meta { color: var(--secondary); font-size: 12px; }
.budget-plan-meta b { color: var(--ink); font-size: 14px; font-variant-numeric: tabular-nums; }
.budget-plan-body { display: grid; gap: 14px; padding: 14px; }
.budget-overview { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.budget-metric { display: grid; gap: 2px; padding: 11px 12px; border: 1px solid var(--line); border-radius: 8px; background: var(--ground); }
.budget-metric span { color: var(--secondary); font-size: 12px; }
.budget-metric strong { font-size: 22px; line-height: 1.25; font-variant-numeric: tabular-nums; }
.budget-metric small { color: var(--secondary); font-size: 11px; }
.budget-metric.positive strong { color: #176347; }
.budget-progress { display: grid; gap: 6px; padding: 10px 12px; border: 1px solid #d5cff0; border-radius: 8px; background: #f7f5ff; }
.budget-progress > div { display: flex; justify-content: space-between; gap: 10px; font-size: 13px; }
.budget-progress span { color: #4e3ca2; font-weight: 600; font-variant-numeric: tabular-nums; }
.budget-progress progress { width: 100%; height: 8px; accent-color: var(--accent); }
.budget-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.budget-approval { padding: 10px 12px; border-radius: 8px; background: #fff8f2; border: 1px solid #efd0bd; }
.budget-approval small { flex-basis: 100%; color: var(--secondary); }
.budget-review { margin: -4px 0 0; color: var(--secondary); font-size: 12px; }
.budget-toolbar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
.budget-tabs { display: inline-flex; flex-wrap: wrap; gap: 4px; padding: 3px; border: 1px solid var(--line); border-radius: 8px; background: var(--ground); }
.budget-tabs button { padding: 6px 10px; border-radius: 6px; color: var(--secondary); font-size: 12px; }
.budget-tabs button[aria-pressed="true"] { background: var(--surface); color: var(--accent); font-weight: 650; box-shadow: 0 1px 4px #24314c26; }
.budget-search { display: inline-flex; align-items: center; gap: 6px; color: var(--secondary); font-size: 12px; }
.budget-actions input, .budget-search input { width: 108px; min-height: 32px; padding: 5px 8px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--ink); }
.budget-search input { width: min(230px, 60vw); }
.budget-table { overflow: auto; max-width: 100%; border: 1px solid var(--line); border-radius: 8px; }
.budget-table table { width: 100%; min-width: 900px; border-collapse: collapse; text-align: left; }
.budget-table th { position: sticky; top: 0; z-index: 1; padding: 8px 10px; background: #f6f8fb; color: var(--secondary); font-size: 12px; font-weight: 600; white-space: nowrap; }
.budget-table td { padding: 10px; border-top: 1px solid var(--line); vertical-align: top; font-size: 13px; line-height: 1.5; }
.budget-table tbody tr:hover { background: #fafbfe; }
.budget-items-table th:nth-child(1) { width: 27%; }
.budget-items-table th:nth-child(2) { width: 35%; }
.budget-items-table th:nth-child(3), .budget-items-table th:nth-child(4) { width: 13%; }
.budget-items-table th:nth-child(5) { width: 12%; }
.budget-case-cell strong, .budget-need-cell > span { display: block; font-weight: 600; }
.budget-case-cell small, .budget-need-cell small, .budget-table td > small { display: block; margin-top: 3px; color: var(--secondary); font-size: 12px; }
.budget-case-cell code { font-size: 11px; }
.budget-need-cell > span { font-weight: 500; }
.budget-status { display: inline-flex; align-items: center; padding: 2px 7px; border-radius: 5px; background: #eff2f6; color: #4b586d; font-size: 12px; font-weight: 600; white-space: nowrap; }
.budget-status.positive { color: #176347; background: #e8f5ee; }
.budget-status.active { color: #4e3ca2; background: var(--purple-soft); }
.budget-status.warning { color: #835217; background: #fbf0dd; }
.budget-status.negative { color: #963644; background: #fcecef; }
.budget-section-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 10px; padding-top: 2px; }
.budget-section-head h3 { margin: 0; font-size: 14px; }
.budget-section-head small { color: var(--secondary); font-size: 12px; }
.budget-empty-note { margin: 0; padding: 11px 12px; border-radius: 8px; background: var(--ground); color: var(--secondary); font-size: 13px; }
.budget-reconcile { padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px; background: var(--ground); }
.budget-reconcile label:last-of-type { flex: 1 1 260px; }
.budget-reconcile label:last-of-type input { width: 100%; }
@media (max-width: 760px) {
  .budget-overview { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 460px) {
  .budget-plan-body { padding: 10px; }
  .budget-overview { grid-template-columns: minmax(0, 1fr); }
  .budget-toolbar { align-items: stretch; }
  .budget-search { display: grid; }
  .budget-search input { width: 100%; }
}
</style>
