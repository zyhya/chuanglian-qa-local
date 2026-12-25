<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { Download, Filter, Search, Sparkles } from "lucide-vue-next";
import {
  actionNames,
  batchIssueActions,
  dismissedFrom,
  issueActionsFor,
  issueActions,
  issueStates,
  reopenState,
  text,
  updateIssue,
  updateIssues,
  type BatchIssueAction,
  type Issue,
  type IssueBook,
  type IssueChange,
} from "./quality";
import {
  demoCaseBook,
  downloadDemoDefectsExcel,
  exportDemoRecords,
} from "./demoDossier";
import type { RepositoryUpdate, Space, Ticket } from "./tickets";
import Modal from "./Modal.vue";
import CodeAnalysis from "./CodeAnalysis.vue";
import DefectEvidence from "./DefectEvidence.vue";
import AiDefectModal from "./AiDefectModal.vue";
import "./ticketCases.css";

const p = defineProps<{
  book: IssueBook;
  ticket: Ticket;
  space: Space;
  busy: boolean;
  readOnly?: boolean;
  personal?: boolean;
  runsHref?: string;
}>();
const emit = defineEmits<{ retest: [issue: Issue]; updated: []; repositorySaved: [update: RepositoryUpdate] }>();
const query = ref(""),
  filter = ref(""),
  severityOrder = ref(""),
  severityFilter = ref(""),
  page = ref(1);
const severityLevels = ["致命", "严重", "一般", "轻微"];
const severity = (i: Issue) => text(i.record.severity) || "待评估";
const reporter = (i: Issue) => text(i.record.reporter) || "平台";
function severityRank(i: Issue) {
  const label = severity(i).trim().toLowerCase();
  if (label === "待评估") return 5;
  if (/致命|紧急|阻断|\bs1\b|\bp0\b|critical|blocker/.test(label)) return 1;
  if (/严重|高|\bs2\b|\bp1\b|major|high/.test(label)) return 2;
  if (/轻微|建议|低|\bs4\b|\bp3\b|minor|low|trivial/.test(label)) return 4;
  return 3;
}
const filtered = computed(() => {
  const rows = p.book.issues.filter(
    (i) =>
      (!filter.value || i.state === filter.value) &&
      (!severityFilter.value || severity(i) === severityFilter.value) &&
      (i.number + " " + text(i.record.title))
        .toLowerCase()
        .includes(query.value.trim().toLowerCase()),
  );
  if (severityOrder.value)
    rows.sort((a, b) => {
      const x = severityRank(a), y = severityRank(b);
      return x === 5 || y === 5 ? x - y : (x - y) * (severityOrder.value === "high" ? 1 : -1);
    });
  return rows;
});
const pages = computed(() =>
  Math.max(1, Math.ceil(filtered.value.length / 15)),
);
const visible = computed(() =>
  filtered.value.slice((page.value - 1) * 15, page.value * 15),
);
watch([query, filter, severityOrder, severityFilter], () => (page.value = 1));
watch(pages, (n) => (page.value = Math.min(n, page.value)));
const base = computed(() => "/api/tickets/" + p.ticket.id + "/casework/");
const exportQuery = computed(() => {
  const params = new URLSearchParams();
  if (query.value.trim()) params.set("query", query.value.trim());
  if (filter.value) params.set("state", filter.value);
  if (severityFilter.value) params.set("severity", severityFilter.value);
  if (severityOrder.value) params.set("order", severityOrder.value);
  const value = params.toString();
  return value ? "?" + value : "";
});
const selected = ref<Issue>(),
  mode = ref(""),
  form = ref<IssueChange>({ action: "" }),
  fields = ref<Record<string, string>>({});
const busy = ref(false),
  error = ref(""),
  notice = ref("");
const aiOpen = ref(false);
const picked = ref(new Map<number, Issue>());
const batchRows = ref<Issue[]>([]);
const batchMode = ref<BatchIssueAction>();
const batchForm = ref<IssueChange>({ action: "" });
const batchSeverity = ref(""), batchSeverityReason = ref("");
const bulkOptions = batchIssueActions.map(action => ({
  action, label: `批量${actionNames[action]}`,
}));
const bulkSubmitLabels: Record<BatchIssueAction, string> = {
  confirm: "确认缺陷", assign: "确认分配", handle: "提交处理结果", dismiss: "确认直接关闭",
};
const bulkNotices: Record<BatchIssueAction, string> = {
  confirm: "已确认", assign: "已分配", handle: "已登记修复", dismiss: "已按非缺陷关闭",
};
const availableActions = computed(() => batchIssueActions.filter(action =>
  picked.value.size && [...picked.value.values()].every(i => issueActions[i.state]?.includes(action)),
));
const canSelect = (i: Issue) => batchIssueActions.some(action => issueActions[i.state]?.includes(action));
const selectablePage = computed(() => visible.value.filter(canSelect));
const pageSelected = computed(() => selectablePage.value.filter(i => picked.value.has(i.id)).length);
watch([query, filter, severityFilter, () => p.ticket.id, () => p.space], () => picked.value.clear());

function toggleIssues(rows: Issue[], checked: boolean) {
  for (const row of rows) {
    if (checked) picked.value.set(row.id, row);
    else picked.value.delete(row.id);
  }
}

function openBatch(action: BatchIssueAction) {
  if (p.readOnly || !availableActions.value.includes(action)) return;
  batchRows.value = [...picked.value.values()];
  batchMode.value = action;
  batchForm.value = { action };
  batchSeverity.value = batchSeverityReason.value = "";
  notice.value = error.value = "";
}

function closeBatch() {
  if (!busy.value) batchMode.value = undefined;
}

async function saveBatch() {
  const action = batchMode.value;
  if (!action || p.readOnly || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const payload = { ...batchForm.value, action };
    if (action === "confirm" && batchSeverity.value) {
      payload.record = { severity: batchSeverity.value, severityReason: batchSeverityReason.value };
    }
    await updateIssues(p.space, p.ticket, batchRows.value, payload);
    notice.value = `${bulkNotices[action]} ${batchRows.value.length} 条缺陷`;
    picked.value.clear();
    batchMode.value = undefined;
    emit("updated");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
const issue = computed(
  () =>
    p.book.issues.find((i) => i.id === selected.value?.id) || selected.value,
);
const runs = computed(() =>
  p.book.retests.filter((b) => b.issue === issue.value?.id),
);
const evidenceFiles = computed(() =>
  p.book.defectAssets?.filter(
    (a) =>
      a.kind === "evidence" &&
      (issue.value?.originRef === a.ref ||
        issue.value?.sources.some((s) => s.ref === a.ref)),
  ),
);
const infoFields: Record<string, string> = {
  module: "测试模块",
  reporter: "提出人",
  preconditions: "前置条件",
  steps: "复现步骤",
  expected: "预期结果",
  actual: "实际结果",
  data: "测试数据",
};
function aiCreated(count: number) {
  aiOpen.value = false;
  notice.value = `AI 已识别并创建 ${count} 条待确认缺陷`;
  emit("updated");
}
const editable = { title: "缺陷标题", ...infoFields };
const date = (n: number) =>
  new Date(n).toLocaleString("zh-CN", { hour12: false });
const batch = (n: number, number?: number) =>
  n > 0 ? "第 " + (number ?? n) + " 批" : n < 0 ? "第 " + -n + " 次提测" : "本轮提测";
const env = (i: Issue) =>
  i.record.environments
    ?.map((e: any) =>
      [e.name, e.environment, e.entry].filter(Boolean).join(" · "),
    )
    .join("\n") ||
  i.record.environment ||
  p.ticket.target ||
  "—";
const link = (s: string) => /^https?:\/\//i.test(s);
function open(i: Issue, action: string) {
  notice.value = error.value = "";
  if (
    action !== "detail" &&
    (p.readOnly || !issueActionsFor(i).includes(action))
  )
    return;
  if (["retest", "again"].includes(action)) {
    emit("retest", i);
    return;
  }
  selected.value = i;
  mode.value = action;
  form.value = {
    action,
    ...(action === "confirm" ? { external: i.external } : {}),
  };
  fields.value = Object.fromEntries(
    [...Object.keys(editable), "evidence", "severity", "severityReason"].map((k) => [k, text(i.record[k])]),
  );
}
function close() {
  if (!busy.value) selected.value = undefined;
}
async function save() {
  const i = selected.value;
  if (!i || busy.value || p.readOnly) return;
  if (
    issue.value?.revision !== i.revision ||
    !issueActionsFor(i).includes(mode.value)
  ) {
    error.value = "缺陷已更新，请关闭窗口后重新操作";
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const data = { ...form.value };
    if (mode.value === "confirm")
      data.record = Object.fromEntries(
        Object.entries(fields.value).filter(([k, v]) => v !== text(i.record[k])),
      );
    await updateIssue(p.space, p.ticket, i, data);
    notice.value =
      i.number +
      " · " +
      (
        {
          confirm: "已确认，等待分配",
          assign: "已分配给 " + data.handler,
          handle: "已登记修复，等待测试人员发起复测",
          manualVerify: "已登记人工复测通过，等待关闭",
          close: "已关闭",
          dismiss: "已按非缺陷关闭",
          reopen: "已重新打开",
        } as Record<string, string>
      )[mode.value];
    selected.value = undefined;
    emit("updated");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function download(xlsx: boolean) {
  const data = demoCaseBook(p.ticket);
  data.defects = filtered.value.map((i) => ({
    batch: i.originRef?.startsWith("b")
      ? Number(i.originRef.slice(1))
      : i.originRef && i.originRef !== p.book.reports[0]?.ref
        ? -Number(i.originRef.slice(1))
        : 0,
    record: {
      缺陷编号: i.number,
      严重程度判定依据: text(i.record.severityReason),
      标题: i.record.title,
      严重程度: severity(i),
      状态: issueStates[i.state],
      关闭原因: i.state === "closed" ? i.events[0]?.detail || "" : "",
      处理人: i.handler,
      修复说明: i.resolution,
      修复版本: i.fixVersion,
      用例编号: i.sources.map((s) => s.code).join("、"),
      发现版本: i.record.version,
      测试环境: env(i),
      前置条件: text(i.record.preconditions),
      复现步骤: text(i.record.steps),
      预期结果: text(i.record.expected),
      实际结果: text(i.record.actual),
      "测试数据/记录": text(i.record.data),
      证据: text(i.record.evidence),
      外部缺陷单: i.external,
    },
  }));
  if (xlsx) await downloadDemoDefectsExcel(p.ticket, data);
  else exportDemoRecords(p.ticket, data, "defects");
}
</script>

<template>
  <section
    class="ticket-card ticket-case-panel defect-panel"
    :class="{ 'defect-readonly': readOnly }"
  >
    <header class="ticket-cases-head">
      <h2>
        缺陷记录 <span class="count">{{ book.issues.length }}</span>
      </h2>
      <div class="case-utilities">
        <button v-if="!readOnly && ticket.productId" class="case-utility" type="button" @click="aiOpen = true">
          <Sparkles :size="15" aria-hidden="true" />AI 文案建缺陷
        </button>
        <a
          v-if="!readOnly && !personal"
          class="case-utility"
          :href="'#' + space + '/tickets/' + ticket.id + '/report'"
          >从执行报告登记</a
        >
        <template v-if="book.issues.length">
          <template v-if="space === 'team'">
            <a class="case-utility" :href="base + 'defects.xlsx' + exportQuery" download
              ><Download :size="15" />导出 Excel</a
            >
            <a class="case-utility" :href="base + 'export/defects' + exportQuery" download
              ><Download :size="15" />导出 JSON</a
            >
          </template>
          <template v-else>
            <button class="case-utility" @click="download(true)">
              <Download :size="15" />导出 Excel
            </button>
            <button class="case-utility" @click="download(false)">
              <Download :size="15" />导出 JSON
            </button>
          </template>
        </template>
      </div>
    </header>
    <div class="case-list-tools">
      <label class="search"
        ><Search :size="16" aria-hidden="true" /><input
          type="search"
          v-model="query"
          aria-label="搜索缺陷编号或标题"
          placeholder="搜索缺陷编号或标题"
      /></label>
      <label class="case-select"
        ><Filter :size="15" aria-hidden="true" />
        <select v-model="filter" aria-label="筛选缺陷状态">
          <option value="">全部状态</option>
          <option
            v-for="(label, state) in issueStates"
            :key="state"
            :value="state"
          >
            {{ label }}
          </option>
        </select>
      </label>
      <label class="case-select">
        <select v-model="severityFilter" aria-label="筛选严重程度">
          <option value="">全部严重程度</option>
          <option v-for="level in [...severityLevels, '待评估']" :key="level" :value="level">{{ level }}</option>
        </select>
        <select v-model="severityOrder" aria-label="按严重程度排序">
          <option value="">默认排序</option>
          <option value="high">严重程度从高到低</option>
          <option value="low">严重程度从低到高</option>
        </select>
      </label>
      <span class="case-main-action muted">{{ filtered.length }} 条记录</span>
    </div>
    <div v-if="!readOnly && picked.size" class="case-list-tools defect-bulk-tools">
      <span role="status">已选 {{ picked.size }} 条</span>
      <button v-for="option in bulkOptions" :key="option.action" type="button"
        class="btn small" :class="{ danger: option.action === 'dismiss' }"
        :disabled="p.busy || busy || !availableActions.includes(option.action)" @click="openBatch(option.action)">
        {{ option.label }}
      </button>
      <button type="button" class="text-btn" @click="picked.clear()">取消选择</button>
      <small v-if="!availableActions.length" class="muted">所选缺陷没有可共同执行的操作，请按状态筛选。</small>
    </div>
    <div v-if="notice" class="defect-notice" role="status">{{ notice }}</div>
    <table v-if="visible.length" class="defect-table" aria-label="缺陷列表">
      <thead>
        <tr>
          <th v-if="!readOnly" class="defect-check">
            <input type="checkbox" aria-label="选择本页可操作缺陷"
              :checked="selectablePage.length > 0 && pageSelected === selectablePage.length"
              :indeterminate="pageSelected > 0 && pageSelected !== selectablePage.length"
              :disabled="!selectablePage.length || busy || p.busy"
              @change="toggleIssues(selectablePage, ($event.target as HTMLInputElement).checked)" />
          </th>
          <th class="defect-number">缺陷编号</th>
          <th class="defect-name">缺陷标题</th>
          <th class="defect-severity" :aria-sort="severityOrder ? severityOrder === 'high' ? 'descending' : 'ascending' : 'none'">严重程度</th>
          <th class="defect-state">状态</th>
          <th class="defect-reporter">提出人</th>
          <th class="defect-handler">处理人</th>
          <th v-if="!readOnly">操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="i in visible" :key="i.id">
          <td v-if="!readOnly" class="defect-check">
            <input type="checkbox" :aria-label="'选择缺陷 ' + i.number"
              :checked="picked.has(i.id)" :disabled="busy || p.busy || (!canSelect(i) && !picked.has(i.id))"
              @change="toggleIssues([i], ($event.target as HTMLInputElement).checked)" />
          </td>
          <td class="defect-number">
            <code>{{ i.number }}</code>
          </td>
          <td class="defect-name">
            <button class="defect-title" @click="open(i, 'detail')">
              {{ i.record.title || "未填写标题" }}
            </button>
          </td>
          <td class="defect-severity">
            <span
              class="severity"
              :class="{
                high: /严重|致命|紧急|阻断|S1|S2/i.test(severity(i)),
                low: /轻微|建议|低|S4/i.test(severity(i)),
              }"
              >{{ severity(i) }}</span
            >
          </td>
          <td class="defect-state">
            <span :class="['defect-status', i.state]">{{
              issueStates[i.state]
            }}</span>
            <small v-if="i.manualCase" class="manual-label">手动用例</small>
            <small v-else-if="i.ai" class="manual-label">AI 建单</small>
            <small v-else-if="i.manual" class="manual-label">手工登记</small>
            <small v-if="dismissedFrom(i)" class="dismissed-label"
              >非缺陷</small
            >
          </td>
          <td class="defect-reporter">
            <span class="handler" :title="reporter(i)">{{ reporter(i) }}</span>
          </td>
          <td class="defect-handler">
            <span class="handler" :title="i.handler">{{
              i.handler || "—"
            }}</span>
          </td>
          <td v-if="!readOnly">
            <div class="defect-actions">
              <button
                v-for="action in issueActionsFor(i)"
                :key="action"
                class="text-btn"
                :class="{ danger: action === 'dismiss' }"
                :title="
                  action === 'dismiss'
                    ? '按非缺陷关闭，保留原测试结果'
                    : undefined
                "
                :disabled="p.busy || busy"
                @click="open(i, action)"
              >
                {{ actionNames[action] }}
              </button>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
    <div v-else class="case-list-empty">
      <p>
        {{
          book.issues.length
            ? "没有符合筛选条件的缺陷。"
            : "暂无缺陷。执行器发现的缺陷和从执行报告登记的缺陷都会显示在这里。"
        }}
      </p>
      <button
        v-if="book.issues.length"
        class="text-btn"
        @click="
          query = '';
          filter = '';
          severityFilter = '';
        "
      >
        清除筛选
      </button>
    </div>
    <footer
      class="case-list-footer"
      v-if="pages > 1 || book.defectAssets?.length"
    >
      <details v-if="book.defectAssets?.length" class="original-files">
        <summary>原始批次文件</summary>
        <a
          v-for="a in book.defectAssets"
          :key="a.batch + a.kind"
          :href="base + 'files/' + a.batch + '/' + a.kind"
          download
          >{{ batch(a.batch, a.number) }} ·
          {{ a.kind === "defects" ? "原始缺陷 Excel" : "证据包" }}</a
        >
      </details>
      <div class="case-pages" v-if="pages > 1">
        <button class="btn small" :disabled="page <= 1" @click="page--">
          上一页</button
        >{{ page }} / {{ pages
        }}<button class="btn small" :disabled="page >= pages" @click="page++">
          下一页
        </button>
      </div>
    </footer>
  </section>

  <AiDefectModal v-if="aiOpen" :space="space" :ticket="ticket"
    @close="aiOpen = false" @created="aiCreated" />

  <Modal v-if="batchMode" :title="batchMode === 'dismiss' ? '确认批量直接关闭' : '批量' + actionNames[batchMode]"
    :subtitle="`共 ${batchRows.length} 条缺陷`" @close="closeBatch">
    <form @submit.prevent="saveBatch">
      <div class="modal-body form-body">
        <p v-if="batchMode === 'dismiss'">所选缺陷将按「非缺陷」关闭，原测试结果及操作历史会保留。</p>
        <p v-else-if="batchMode === 'confirm'">请核对所选缺陷。确认后统一进入待分配。</p>
        <ul class="bulk-defect-list">
          <li v-for="row in batchRows" :key="row.id"><code>{{ row.number }}</code> {{ row.record.title }}</li>
        </ul>
        <template v-if="batchMode === 'confirm'">
          <label class="field">统一严重程度
            <select v-model="batchSeverity" :required="batchRows.some(i => severity(i) === '待评估')">
              <option value="">保留各条已有等级</option>
              <option v-for="level in severityLevels" :key="level" :value="level">{{ level }}</option>
            </select>
          </label>
          <label v-if="batchSeverity" class="field">判定依据 <b>*</b>
            <textarea v-model.trim="batchSeverityReason" maxlength="2000" required />
          </label>
        </template>
        <label v-if="batchMode === 'assign'" class="field">处理人
          <input v-model.trim="batchForm.handler" maxlength="80" required />
        </label>
        <template v-if="batchMode === 'handle'">
          <label class="field">共同修复说明<textarea v-model.trim="batchForm.resolution" maxlength="6000" required /></label>
          <label class="field">修复版本<input v-model.trim="batchForm.fixVersion" maxlength="80" /></label>
          <p class="muted">登记后统一进入待复测。</p>
        </template>
        <label class="field">{{ batchMode === 'dismiss' ? '关闭理由（选填）' : '备注（选填）' }}
          <textarea v-model.trim="batchForm.remark" maxlength="2000" />
        </label>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </div>
      <footer class="modal-foot">
        <button type="button" class="btn" :disabled="busy" @click="closeBatch">取消</button>
        <button type="submit" class="btn" :class="batchMode === 'dismiss' ? 'danger' : 'primary'" :disabled="busy">
          {{ busy ? '提交中…' : bulkSubmitLabels[batchMode] }}
        </button>
      </footer>
    </form>
  </Modal>

  <Modal
    v-if="issue"
    class="defect-modal"
    :wide="['detail', 'progress', 'confirm', 'handle'].includes(mode)"
    :title="actionNames[mode]"
    :subtitle="issue.number + ' · ' + issueStates[issue.state]"
    @close="close"
  >
    <form @submit.prevent="save">
      <div class="modal-body form-body">
        <h3 v-if="mode !== 'confirm'">{{ issue.record.title }}</h3>
        <dl class="defect-facts">
          <template v-if="['detail', 'confirm', 'progress'].includes(mode)">
            <dt>关联用例</dt>
            <dd>
              {{
                issue.sources
                  .map(
                    (s) =>
                      s.code +
                      "（" +
                      (s.manualCase
                        ? "手动执行"
                        : s.manual
                          ? "手工登记"
                          : book.reports.find((r) => r.ref === s.ref)?.label ||
                            s.ref) +
                      "）",
                  )
                  .join("、") || "—"
              }}
            </dd>
            <dt>发现版本</dt>
            <dd>
              {{ issue.record.version || ticket.version }} ·
              {{ severity(issue) }}
            </dd>
            <dt>测试环境</dt>
            <dd>{{ env(issue) }}</dd>
            <template v-if="issue.record.severityReason">
              <dt>严重程度判定依据</dt><dd>{{ issue.record.severityReason }}</dd>
            </template>
            <template v-if="issue.parent"
              ><dt>关联缺陷</dt>
              <dd>
                {{
                  book.issues.find((x) => x.id === issue?.parent)?.number ||
                  "#" + issue.parent
                }}
              </dd></template
            >
          </template>
          <template v-if="mode !== 'confirm'"
            ><dt>{{ mode === "assign" ? "当前处理人" : "处理人" }}</dt>
            <dd>{{ issue.handler || "—" }}</dd></template
          >
          <template v-if="mode === 'dismiss' || dismissedFrom(issue)">
            <dt>关闭原因</dt>
            <dd>非缺陷</dd>
          </template>
          <template
            v-if="
              ['detail', 'progress', 'close', 'dismiss', 'reopen'].includes(
                mode,
              ) && issue.resolution
            "
          >
            <dt>修复说明</dt>
            <dd>{{ issue.resolution }}</dd>
            <dt>修复版本</dt>
            <dd>{{ issue.fixVersion || "—" }}</dd>
          </template>
        </dl>
        <template v-if="mode === 'confirm'">
          <label class="field">严重程度 <b>*</b>
            <select v-model="fields.severity" required>
              <option value="" disabled>请选择严重程度</option>
              <option v-if="fields.severity && !severityLevels.includes(fields.severity)" :value="fields.severity" disabled>{{ fields.severity }}（请选择等级）</option>
              <option v-for="level in severityLevels" :key="level" :value="level">{{ level }}</option>
            </select>
          </label>
          <label class="field">严重程度判定依据
            <textarea v-model.trim="fields.severityReason" maxlength="2000"
              :required="fields.severity !== text(issue.record.severity)"
              placeholder="说明影响范围、业务后果及相关证据，修改等级时必填" />
          </label>
          <label class="field" v-for="(label, k) in editable" :key="k"
            >{{ label }}
            <b v-if="['title', 'steps', 'expected', 'actual'].includes(k)">*</b>
            <input v-if="k === 'title'" v-model.trim="fields[k]" required maxlength="300" />
            <textarea
              v-else
              v-model="fields[k]"
              :required="['steps', 'expected', 'actual'].includes(k)"
              :rows="k === 'steps' ? 5 : 2"
            />
          </label>
        </template>
        <template v-if="mode === 'assign'">
          <label class="field"
            >处理人 <b>*</b
            ><input
              v-model.trim="form.handler"
              required
              maxlength="80"
              autofocus
              placeholder="请输入处理人姓名"
          /></label>
          <label class="field"
            >分配备注<textarea
              v-model.trim="form.remark"
              maxlength="2000"
              placeholder="选填"
            />
          </label>
        </template>
        <template v-if="mode === 'manualVerify'">
          <p v-if="issue.manualCase">
            确认已按原缺陷场景完成人工复测且结果通过？提交后缺陷进入「待关闭」，关联手动用例更新为「已通过」。
          </p>
          <p v-else>确认已完成人工复测且结果通过？提交后缺陷进入「待关闭」。</p>
          <label class="field">复测备注（选填）
            <textarea v-model.trim="form.remark" maxlength="2000" rows="3"
              placeholder="填写复测环境、验证结果或补充说明" />
          </label>
        </template>
        <template v-if="mode === 'handle'">
          <CodeAnalysis
            :ticket="ticket"
            :issue="issue"
            :space="space"
            @repository-saved="emit('repositorySaved', $event)"
          />
          <label class="field"
            >修复说明 <b>*</b
            ><textarea
              v-model.trim="form.resolution"
              required
              maxlength="6000"
              placeholder="请填写已完成的改动和影响范围"
            />
          </label>
          <label class="field"
            >修复版本<input
              v-model.trim="form.fixVersion"
              maxlength="80"
              placeholder="选填，发起复测时自动带入"
          /></label>
          <label class="field"
            >备注<textarea
              v-model.trim="form.remark"
              maxlength="2000"
              placeholder="选填"
            />
          </label>
          <small class="muted"
            >登记后进入待复测，由测试人员手动发起复测。</small
          >
        </template>
        <p v-if="mode === 'close'">
          原失败用例已全部复测通过，确认关闭此缺陷？
        </p>
        <template v-if="mode === 'dismiss'">
          <p>
            确认将此记录按「非缺陷」直接关闭？无需再发起复测，原测试结果和证据会保留。
          </p>
          <label class="field">
            关闭说明（选填）
            <textarea
              v-model.trim="form.remark"
              rows="3"
              maxlength="2000"
              placeholder="可补充判定依据，便于后续查阅"
            />
          </label>
        </template>
        <p v-if="mode === 'reopen'">
          重新打开后将返回「{{ issueStates[reopenState(issue)] }}」<template
            v-if="issue.handler"
            >，仍由 {{ issue.handler }} 跟进</template
          >，保留历次处理与复测记录。
        </p>
        <template v-if="mode === 'detail'">
          <dl class="defect-facts">
            <template v-if="issue.record.sourceText">
              <dt>来源文案</dt>
              <dd>{{ text(issue.record.sourceText) }}</dd>
            </template>
            <template v-for="(label, k) in infoFields" :key="k"
              ><dt>{{ label }}</dt>
              <dd>{{ text(issue.record[k]) || "—" }}</dd></template
            >
            <template v-if="issue.external"
              ><dt>外部缺陷单</dt>
              <dd>
                <a
                  v-if="link(issue.external)"
                  :href="issue.external"
                  target="_blank"
                  rel="noreferrer"
                  >{{ issue.external }}</a><span v-else>{{
                  issue.external
                }}</span>
              </dd></template
            >
          </dl>
        </template>
        <DefectEvidence
          v-if="mode === 'confirm' || mode === 'detail'"
          :key="issue.id"
          :space="space"
          :ticket-id="ticket.id"
          :issue-id="issue.id"
          :editable="mode === 'confirm'"
          v-model="fields.evidence"
        >
          <a
            class="case-utility"
            v-for="a in evidenceFiles"
            :key="a.batch"
            :href="base + 'files/' + a.batch + '/evidence'"
            download
          >
            <Download :size="15" />{{ batch(a.batch, a.number) }} · 下载证据包
          </a>
        </DefectEvidence>
        <template v-if="mode === 'confirm'">
          <label class="field"
            >外部缺陷单号或链接<input
              v-model.trim="form.external"
              maxlength="2000"
              placeholder="选填"
          /></label>
        </template>
        <template v-if="mode === 'detail'">
          <details v-if="issue.record.evidenceDetails">
            <summary>原始证据明细</summary>
            <pre>{{
              JSON.stringify(issue.record.evidenceDetails, null, 2)
            }}</pre>
          </details>
          <CodeAnalysis
            v-if="ticket.gitRepo && !readOnly"
            :ticket="ticket"
            :issue="issue"
            :space="space"
            readonly
          />
        </template>
        <template
          v-if="['progress', 'detail', 'close'].includes(mode) && runs.length"
        >
          <h4>复测记录</h4>
          <details v-for="(r, n) in runs" :key="r.id" :open="n === 0">
            <summary>
              复测 #{{ r.id }} · 原用例 {{ r.original }} · 关联回归
              {{ r.regression }}
            </summary>
            <div v-for="g in r.groups" :key="g.run" class="defect-run">
              <b
                >{{ g.target.product }} · {{ g.target.version }} · 第
                {{ g.number ?? g.run }} 批</b
              >
              <p v-for="a in g.items" :key="a.code">
                {{ a.code }} · {{ a.title }} · {{ a.status }}
              </p>
            </div>
          </details>
          <a
            :href="runsHref || '#' + space + '/tickets/' + ticket.id + '/runs'"
            @click="close"
            >查看执行批次</a
          >
        </template>
        <template v-if="['detail', 'progress'].includes(mode)">
          <h4>处理记录</h4>
          <p v-if="!issue.events.length" class="muted">暂无处理记录</p>
          <ol v-else class="defect-history">
            <li v-for="(event, index) in issue.events" :key="index">
              <div>
                <strong>{{ event.actor }}</strong><time>{{
                  date(event.at)
                }}</time>
              </div>
              <p>{{ event.detail }}</p>
              <small
                >{{ issueStates[event.previous] }} →
                {{ issueStates[event.state] }}</small
              >
            </li>
          </ol>
        </template>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </div>
      <footer class="modal-foot">
        <button type="button" class="btn" :disabled="busy" @click="close">
          {{ ["detail", "progress"].includes(mode) ? "关闭窗口" : "取消" }}
        </button>
        <button
          v-if="!['detail', 'progress'].includes(mode)"
          class="btn"
          :class="mode === 'dismiss' ? 'danger' : 'primary'"
          :disabled="busy"
          type="submit"
        >
          {{
            busy
              ? "提交中…"
              : mode === "handle"
                ? "提交处理结果"
                : mode === "assign"
                  ? "确认分配"
                  : mode === "dismiss"
                    ? "确认直接关闭"
                    : actionNames[mode]
          }}
        </button>
      </footer>
    </form>
  </Modal>
</template>

<style scoped>
.count {
  font: 600 13px/22px system-ui;
  color: var(--secondary);
  background: var(--ground);
  padding: 0 8px;
  border-radius: 6px;
}
.defect-panel {
  overflow: hidden;
}
.defect-table {
  width: 100%;
  table-layout: fixed;
  white-space: normal;
}
.defect-table :is(th, td) {
  padding: 13px 10px;
  text-align: left;
  overflow-wrap: anywhere;
  vertical-align: middle;
}
.defect-table th {
  background: #f6f8fb;
  padding-block: 10px;
}
.defect-table .defect-check {
  width: 40px;
  text-align: center;
}
.defect-table .defect-number {
  padding-left: var(--case-gutter);
  width: 20%;
}
.defect-table .defect-severity {
  width: 90px;
}
.defect-table .defect-state {
  width: 100px;
}
.defect-table .defect-reporter {
  width: 10%;
}
.defect-table .defect-handler {
  width: 10%;
}
.defect-panel:not(.defect-readonly) .defect-table :is(th, td):last-child {
  width: 250px;
  padding-right: var(--case-gutter);
  text-align: right;
}
.defect-table code,
.handler {
  font-size: 13px;
  color: var(--secondary);
}
.defect-title {
  text-align: left;
  line-height: 1.6;
  font-size: 14px;
  font-weight: 550;
  color: var(--ink);
  overflow-wrap: anywhere;
  white-space: normal;
}
.defect-title:hover {
  color: var(--accent);
  text-decoration: underline;
}
.defect-actions {
  display: flex;
  justify-content: flex-end;
  gap: 4px 10px;
  flex-wrap: wrap;
}
.defect-actions button {
  white-space: nowrap;
  padding-inline: 2px;
  min-height: 28px;
}
.defect-bulk-tools { flex-wrap: wrap; }
.bulk-defect-list { max-height: 180px; overflow: auto; margin: 0; padding-left: 22px; }
.dismissed-label,
.manual-label {
  display: block;
  color: var(--secondary);
  margin: 4px 0 0 10px;
  font-size: 12px;
}
.defect-status,
.severity {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  white-space: nowrap;
}
.severity::before,
.defect-status::before {
  content: "";
  width: 6px;
  height: 6px;
  background: currentColor;
  border-radius: 50%;
}
.severity::before {
  background: #d58920;
}
.severity.high::before {
  background: #dc354d;
}
.severity.low::before {
  background: #5485b6;
}
.defect-status {
  border-radius: 16px;
  padding: 4px 9px;
  font-size: 12px;
  font-weight: 600;
}
.draft {
  color: #a4490e;
  background: #fff1df;
}
.open {
  color: #80620e;
  background: #fdf5cb;
}
.assigned,
.retest {
  color: #245bac;
  background: #e7f0ff;
}
.ready {
  color: #6544c6;
  background: #eeeaff;
}
.verified {
  color: #087553;
  background: #dbf6ed;
}
.closed {
  color: #536174;
  background: #edf1f5;
}
.defect-notice {
  padding: 0 var(--case-gutter) 12px;
  font-size: 13px;
  color: #047553;
}
.original-files {
  font-size: 13px;
  color: var(--secondary);
}
.original-files a {
  display: block;
  margin-block: 8px;
}
summary {
  cursor: pointer;
}
.defect-modal :is(h3, h4, p, dd, pre) {
  margin: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.defect-modal h3 {
  font-size: 17px;
  line-height: 1.55;
}
.defect-modal :is(h4, pre, .defect-run) {
  font-size: 14px;
}
.defect-modal h4 {
  border-top: 1px solid var(--line);
  padding-top: 16px;
}
.defect-modal .form-body {
  font-size: 14px;
  line-height: 1.65;
}
.defect-facts {
  display: grid;
  grid-template-columns: 80px minmax(0, 1fr);
  gap: 10px 12px;
  margin: 0;
}
.defect-facts dt,
.defect-history :is(time, small) {
  color: var(--secondary);
  font-size: 13px;
}
.defect-history {
  list-style: none;
  padding: 0;
  margin: 0;
}
.defect-history li {
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
}
.defect-history li div {
  display: flex;
  gap: 8px;
  justify-content: space-between;
}
.defect-history li:last-child {
  border-bottom: 0;
}
.defect-run {
  background: var(--ground);
  padding: 12px;
  margin-top: 8px;
  border-radius: 8px;
}
@container (max-width:860px) {
  .defect-table,
  .defect-table tbody {
    display: block;
    min-width: 0;
  }
  .defect-table thead {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .defect-table tr {
    display: flex;
    gap: 10px 16px;
    align-items: center;
    flex-wrap: wrap;
    padding: 14px var(--case-gutter);
    border-top: 1px solid var(--line);
  }
  .defect-table tr td:nth-child(n) {
    border: 0;
    padding: 0;
    width: auto;
    max-width: 100%;
  }
  .defect-table tr .defect-number {
    flex: 1 1 auto;
  }
  .defect-table tr .defect-state {
    order: 1;
  }
  .defect-table tr .defect-name {
    order: 2;
    flex: 1 1 100%;
  }
  .defect-table tr .defect-severity,
  .defect-table tr .defect-reporter,
  .defect-table tr .defect-handler {
    order: 3;
  }
  .defect-table tr .defect-reporter::before {
    content: "提出人 ";
    font-size: 12px;
    color: var(--secondary);
  }
  .defect-table tr .defect-handler::before {
    content: "处理人 ";
    font-size: 12px;
    color: var(--secondary);
  }
  .defect-panel:not(.defect-readonly) .defect-table tr td:last-child {
    order: 4;
    margin-left: auto;
    width: auto;
    padding: 0;
  }
}
</style>
