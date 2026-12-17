<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { Download, RefreshCw } from "lucide-vue-next";
import { api } from "./api";
import { engineNames } from "./catalog";

type TokenValues = {
  input_tokens: number | null;
  cached_input_tokens: number | null;
  output_tokens: number | null;
  reasoning_tokens: number | null;
  total_tokens: number | null;
};
type Group = {
  stage?: string;
  provider?: string;
  model?: string;
  effort?: string;
  attempts: number;
  reported: number;
  unknown: number;
  tokens: TokenValues;
  budgetExceeded: number;
  averageWallMs: number | null;
};
type Attempt = TokenValues & {
  id: number;
  ticketId: number;
  batchId: number;
  stage: string;
  attempt: number;
  provider: string;
  model: string;
  effort: string;
  started: number;
  finished: number | null;
  wallMs: number | null;
  result: string;
  errorCode: string;
  usageStatus: string;
  tokenBudget: number;
  budgetExceeded: boolean | null;
  budgetUsed: number | null;
  budgetCachePercent: number | null;
  budgetForecast: number | null;
};
type Summary = {
  days: number;
  generatedAt: number;
  attempts: number;
  results: Record<string, number>;
  reported: number;
  unknown: number;
  forecastBlocked: number;
  tokens: TokenValues;
  budgetExceeded: number;
  averageWallMs: number | null;
  byTicket: Array<Group & { ticket_id: string; title: string; project: string; wallMs: number | null }>;
  byStage: Group[];
  byGroupSize: Array<{
    stage: string; provider: string; model: string; effort: string; runnerMode: string;
    groupSize: number; attempts: number; reused: number; cases: number; unknown: number;
    tokens: number | null; perCase: number | null; wallMs: number | null;
  }>;
  byModel: Group[];
  recentAttempts: Attempt[];
};

const days = ref(30);
const ticketId = ref("");
const query = computed(() => `days=${days.value}` + (ticketId.value ? `&ticket_id=${ticketId.value}` : ""));
let requestId = 0;
const data = ref<Summary | null>(null);
const loading = ref(false);
const error = ref("");
const tokenFields: (keyof TokenValues)[] = ["input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens"];
const tokenLabels: Record<keyof TokenValues, string> = {
  input_tokens: "输入",
  cached_input_tokens: "缓存输入",
  output_tokens: "输出",
  reasoning_tokens: "推理",
  total_tokens: "合计",
};
const resultLabels: Record<string, string> = {
  running: "运行中", passed: "通过", failed: "失败", blocked: "阻塞", cancelled: "已取消",
};
const formatNumber = (value: number | null | undefined) => value == null ? "未知" : new Intl.NumberFormat("zh-CN").format(value);
const formatDuration = (value: number | null | undefined) => value == null ? "未知" : value < 1000 ? `${value} ms` : `${(value / 1000).toFixed(1)} s`;
const formatTime = (value: number | null | undefined) => value == null ? "" : new Date(value).toLocaleString("zh-CN", { hour12: false });
const providerLabel = (provider: string | undefined) => provider ? (engineNames[provider as keyof typeof engineNames] || provider) : "未标注";
const totalTokens = computed(() => data.value?.tokens.total_tokens ?? null);

async function load() {
  const current = ++requestId;
  loading.value = true;
  error.value = "";
  try {
    const response = await api(`stage-usage?${query.value}`) as Summary;
    if (current === requestId) data.value = response;
  } catch (reason) {
    if (current === requestId) error.value = reason instanceof Error ? reason.message : "无法读取用量数据";
  } finally {
    if (current === requestId) loading.value = false;
  }
}

watch(query, () => { data.value = null; void load(); });
onMounted(() => { void load(); });
</script>

<template>
<section class="panel usage-dashboard" aria-label="Token 使用看板">
  <header class="usage-header">
    <div>
      <h2>Token 使用</h2>
      <p>总 Token 使用模型原始上报值。执行预算按未缓存输入、输出和配置比例的缓存输入计算。缺失用量显示为未知。</p>
    </div>
    <div class="usage-actions">
      <button v-if="ticketId" type="button" class="btn" @click="ticketId = ''">提测单 #{{ ticketId }} · 返回全部</button>
      <label class="usage-range">统计范围
        <select v-model.number="days" aria-label="统计天数">
          <option :value="7">最近 7 天</option>
          <option :value="30">最近 30 天</option>
          <option :value="90">最近 90 天</option>
          <option :value="365">最近 365 天</option>
        </select>
      </label>
      <button class="btn" type="button" :disabled="loading" @click="load">
        <RefreshCw :size="15" :class="{ spinning: loading }" />{{ loading ? "读取中…" : "刷新" }}
      </button>
      <a class="btn" :href="`/api/stage-usage/export.csv?${query}`">
        <Download :size="15" />导出 CSV
      </a>
    </div>
  </header>
  <p v-if="error" class="usage-error" role="alert">{{ error }}</p>
  <p v-else-if="!data && loading" class="usage-empty" role="status">正在读取执行用量…</p>
  <template v-else-if="data">
    <div class="usage-kpis">
      <article class="usage-kpi"><span>执行尝试</span><strong>{{ formatNumber(data.attempts) }}</strong><small>已上报 {{ data.reported }} · 未知 {{ data.unknown }} · 发起前拦截 {{ data.forecastBlocked }}</small></article>
      <article class="usage-kpi"><span>总 Token</span><strong>{{ formatNumber(totalTokens) }}</strong><small>仅汇总已上报用量</small></article>
      <article class="usage-kpi"><span>预算触限</span><strong :class="{ danger: data.budgetExceeded > 0 }">{{ formatNumber(data.budgetExceeded) }}</strong><small>工单、阶段或单次调用触限</small></article>
      <article class="usage-kpi"><span>平均耗时</span><strong>{{ formatDuration(data.averageWallMs) }}</strong><small>已完成尝试</small></article>
    </div>
    <div class="usage-token-strip">
      <div v-for="field in tokenFields" :key="field"><span>{{ tokenLabels[field] }}</span><b>{{ formatNumber(data.tokens[field]) }}</b></div>
    </div>
    <article class="usage-block recent-block">
      <h3>按提测单</h3>
      <div class="usage-table-wrap ticket-usage"><table class="usage-table">
        <thead><tr><th>提测单 / 项目</th><th>调用</th><th>总 Token</th><th>输入 / 缓存输入 / 输出</th><th>未知调用</th><th>累计耗时</th><th>预算触限</th><th></th></tr></thead>
        <tbody><tr v-for="row in data.byTicket" :key="row.ticket_id">
          <td>#{{ row.ticket_id }} {{ row.title }}<small>{{ row.project }}</small></td><td>{{ row.attempts }}</td>
          <td><b>{{ formatNumber(row.tokens.total_tokens) }}</b></td>
          <td>{{ formatNumber(row.tokens.input_tokens) }} / {{ formatNumber(row.tokens.cached_input_tokens) }} / {{ formatNumber(row.tokens.output_tokens) }}</td>
          <td>{{ row.unknown }}</td><td>{{ formatDuration(row.wallMs) }}</td><td>{{ row.budgetExceeded }}</td>
          <td><button v-if="!ticketId" type="button" class="btn" @click="ticketId = row.ticket_id">查看明细</button></td>
        </tr><tr v-if="!data.byTicket.length"><td colspan="8" class="usage-empty-cell">所选范围内暂无提测单用量记录</td></tr></tbody>
      </table></div>
    </article>
    <div class="usage-grid">
      <article class="usage-block">
        <h3>按阶段</h3>
        <div class="usage-table-wrap"><table class="usage-table"><thead><tr><th>阶段</th><th>尝试</th><th>上报/未知</th><th>总 Token</th><th>预算触限</th><th>平均耗时</th></tr></thead><tbody>
          <tr v-for="row in data.byStage" :key="row.stage"><td>{{ row.stage }}</td><td>{{ formatNumber(row.attempts) }}</td><td>{{ row.reported }} / {{ row.unknown }}</td><td>{{ formatNumber(row.tokens.total_tokens) }}</td><td>{{ formatNumber(row.budgetExceeded) }}</td><td>{{ formatDuration(row.averageWallMs) }}</td></tr>
          <tr v-if="!data.byStage.length"><td colspan="6" class="usage-empty-cell">暂无阶段数据</td></tr>
        </tbody></table></div>
      </article>
      <article class="usage-block">
        <h3>按模型</h3>
        <div class="usage-table-wrap"><table class="usage-table"><thead><tr><th>提供方 / 模型</th><th>强度</th><th>尝试</th><th>上报/未知</th><th>总 Token</th><th>预算触限</th></tr></thead><tbody>
          <tr v-for="row in data.byModel" :key="`${row.provider}/${row.model}/${row.effort}`"><td>{{ providerLabel(row.provider) }} / {{ row.model || "未标注" }}</td><td>{{ row.effort || "默认" }}</td><td>{{ formatNumber(row.attempts) }}</td><td>{{ row.reported }} / {{ row.unknown }}</td><td>{{ formatNumber(row.tokens.total_tokens) }}</td><td>{{ formatNumber(row.budgetExceeded) }}</td></tr>
          <tr v-if="!data.byModel.length"><td colspan="6" class="usage-empty-cell">暂无模型数据</td></tr>
        </tbody></table></div>
      </article>
    </div>
    <article class="usage-block recent-block">
      <h3>冒烟与回归分组对比</h3>
      <div class="usage-table-wrap"><table class="usage-table">
        <thead><tr><th>阶段 / 执行器</th><th>模型 / 强度</th><th>组大小</th><th>调用 / 复用</th><th>计划条次</th><th>总 Token</th><th>每条 Token</th><th>未知调用</th><th>累计耗时</th></tr></thead>
        <tbody><tr v-for="(row, index) in data.byGroupSize" :key="index">
          <td>{{ row.stage }} / {{ row.runnerMode }}</td><td>{{ providerLabel(row.provider) }} / {{ row.model || '默认' }} / {{ row.effort || '默认' }}</td>
          <td>{{ row.groupSize || '整批' }}</td><td>{{ row.attempts }} / {{ row.reused }}</td><td>{{ row.cases }}</td>
          <td>{{ formatNumber(row.tokens) }}</td><td>{{ formatNumber(row.perCase) }}</td><td>{{ row.unknown }}</td><td>{{ formatDuration(row.wallMs) }}</td>
        </tr></tbody>
      </table></div>
      <small>统计已结束的调用，重试重复计入。每条 Token 按有用量记录的计划条次计算。</small>
    </article>
    <article class="usage-block recent-block">
      <h3>最近执行</h3>
      <div class="usage-table-wrap"><table class="usage-table"><thead><tr><th>时间</th><th>工单/阶段</th><th>模型</th><th>结果</th><th>耗时</th><th>Token</th><th>用量状态</th></tr></thead><tbody>
        <tr v-for="row in data.recentAttempts" :key="row.id"><td class="nowrap">{{ formatTime(row.started) }}</td><td><strong>#{{ row.ticketId }}</strong><small>{{ row.stage }} · 第 {{ row.attempt }} 次</small></td><td><strong>{{ row.model || "未标注" }}</strong><small>{{ providerLabel(row.provider) }} · {{ row.effort || "默认" }}</small></td><td><span class="usage-result" :class="row.result">{{ row.errorCode === "TOKEN_FORECAST" ? "预算不足，未调用" : resultLabels[row.result] || row.result }}</span><small v-if="row.errorCode && row.errorCode !== 'TOKEN_FORECAST'">{{ row.errorCode }}</small></td><td>{{ formatDuration(row.wallMs) }}</td><td>{{ formatNumber(row.total_tokens) }}<small v-if="row.budgetUsed != null">计入预算 {{ formatNumber(row.budgetUsed) }}</small><small v-else-if="row.budgetForecast != null">预计 {{ formatNumber(row.budgetForecast) }}</small></td><td><span class="usage-usage-status" :class="row.usageStatus">{{ row.errorCode === "TOKEN_FORECAST" ? "未调用" : row.usageStatus === "reported" ? "已上报" : "未知" }}</span></td></tr>
        <tr v-if="!data.recentAttempts.length"><td colspan="7" class="usage-empty-cell">暂无执行记录</td></tr>
      </tbody></table></div>
    </article>
  </template>
</section>
</template>

<style scoped>
.usage-dashboard { padding: 0; overflow: hidden; }
.usage-header { display:flex; align-items:flex-start; justify-content:space-between; gap:20px; padding:22px 24px; border-bottom:1px solid #e6e8f0; }
.usage-header h2 { margin:0; font-size:18px; }
.usage-header p { margin:7px 0 0; color:var(--muted, #626b80); font-size:13px; line-height:1.6; max-width:760px; }
.usage-actions { display:flex; align-items:center; flex-wrap:wrap; justify-content:flex-end; gap:8px; }
.usage-range { display:flex; align-items:center; gap:7px; color:#5d667d; font-size:12px; white-space:nowrap; }
.usage-range select { border:1px solid #d8ddea; border-radius:6px; background:#fff; color:#30384d; padding:7px 9px; font:inherit; }
.usage-kpis { display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:12px; padding:20px 24px 0; }
.usage-kpi { border:1px solid #e5e8f0; border-radius:9px; padding:14px 16px; background:#fbfcff; display:flex; flex-direction:column; gap:5px; }
.usage-kpi span { color:#66708a; font-size:12px; }
.usage-kpi strong { font-size:25px; letter-spacing:-.03em; }
.usage-kpi small { color:#788198; font-size:11px; }
.usage-kpi strong.danger { color:#b43645; }
.usage-token-strip { display:grid; grid-template-columns:repeat(5, minmax(0, 1fr)); margin:16px 24px 0; border:1px solid #e5e8f0; border-radius:8px; overflow:hidden; }
.usage-token-strip div { padding:11px 14px; border-right:1px solid #e5e8f0; display:flex; justify-content:space-between; gap:8px; }
.usage-token-strip div:last-child { border-right:0; }
.usage-token-strip span { color:#69728a; font-size:12px; }
.usage-token-strip b { font-size:13px; }
.usage-grid { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:16px; padding:18px 24px 0; }
.usage-block { min-width:0; border:1px solid #e5e8f0; border-radius:9px; overflow:hidden; }
.usage-block h3 { margin:0; padding:13px 16px; background:#f8f9fc; border-bottom:1px solid #e5e8f0; font-size:14px; }
.recent-block { margin:16px 24px 24px; }
.ticket-usage { max-height:360px; }
.ticket-usage td:first-child { white-space:normal; min-width:180px; }
.usage-table-wrap { overflow-x:auto; }
.usage-table { width:100%; border-collapse:collapse; min-width:610px; font-size:12px; }
.usage-table th, .usage-table td { padding:10px 12px; border-bottom:1px solid #edf0f5; text-align:left; vertical-align:top; white-space:nowrap; }
.usage-table th { color:#65708a; background:#fcfdff; font-weight:600; }
.usage-table tbody tr:last-child td { border-bottom:0; }
.usage-table small { display:block; margin-top:3px; color:#7b8499; font-size:11px; }
.nowrap { white-space:nowrap; }
.usage-result, .usage-usage-status { display:inline-block; padding:2px 7px; border-radius:4px; font-size:11px; background:#eef1f6; color:#5d667b; }
.usage-result.passed { background:#e7f6ef; color:#08734f; }
.usage-result.failed { background:#fff0f1; color:#b43645; }
.usage-result.blocked { background:#fff5e5; color:#94611b; }
.usage-result.cancelled { background:#f0edff; color:#6552b5; }
.usage-usage-status.reported { background:#e7f6ef; color:#08734f; }
.usage-usage-status.unknown { background:#fff5e5; color:#94611b; }
.usage-empty-cell, .usage-empty { color:#707a91; text-align:center !important; padding:24px !important; }
.usage-error { margin:18px 24px; color:#b43645; }
.spinning { animation:spin 1s linear infinite; }
@keyframes spin { to { transform:rotate(360deg); } }
@media(max-width:900px) { .usage-kpis { grid-template-columns:repeat(2, minmax(0, 1fr)); } .usage-grid { grid-template-columns:1fr; } }
@media(max-width:680px) { .usage-header { flex-direction:column; padding:16px; } .usage-actions { justify-content:flex-start; } .usage-kpis, .usage-token-strip { margin-left:16px; margin-right:16px; } .usage-kpis { padding-left:0; padding-right:0; grid-template-columns:1fr 1fr; } .usage-token-strip { grid-template-columns:1fr 1fr; } .usage-token-strip div:nth-child(2) { border-right:0; } .usage-grid { padding-left:16px; padding-right:16px; } .recent-block { margin-left:16px; margin-right:16px; } }
</style>
