<script setup lang="ts">
import { computed, onActivated, onDeactivated, ref, watch } from "vue";
import { Archive, ArrowUpDown, ListChecks, Plus, Search, Upload } from "lucide-vue-next";
import Modal from "./Modal.vue";
import CaseDataPlan from "./CaseDataPlan.vue";
import TicketCaseImport from "./TicketCaseImport.vue";
import { caseSearchText, isSmoke, priorityClass, priorityLabel, sortByPriority, type PriorityOrder } from "./caseMeta";
import type { Space, Ticket } from "./tickets";
import type { Catalog } from "./catalog";
import {
  changed,
  saveApproved,
  loadReview,
  decide,
  setCaseSmoke,
  manualConfirmReview,
  text,
  type ReviewRow,
  type ReviewBook,
  type Definition,
  type FunctionNode,
} from "./quality";
import PreflightPanel from "./PreflightPanel.vue";
const p = defineProps<{
  space: Space;
  ticket: Ticket;
  revision: string;
  catalog: Catalog;
}>();
const b = ref<ReviewBook>(),
  ids = ref<string[]>([]),
  err = ref(""),
  notice = ref(""),
  busy = ref(false),
  editor = ref<Definition>(),
  old = ref<ReviewRow>(),
  editorFeature = ref<FunctionNode>(),
  selectedFeatureId = ref(""),
  selectInitialized = ref(""),
  importOpen = ref(false),
  importFeatureId = ref(""),
  manualOpen = ref(false),
  manualReason = ref(""),
  manualBusy = ref(false),
  manualError = ref(""),
  check = ref<InstanceType<typeof PreflightPanel>>();
const fields = [
  "用例标题",
  "测试模块",
  "前置条件",
  "操作步骤",
  "预期结果",
  "需求依据",
  "备注",
];
const reviewPage = ref(1),
  reviewQuery = ref("");
const prioritySort = ref<PriorityOrder>("default");
const scope = ref<"all" | "pending" | "approved">("all");
const coverageOpen = ref(false);
const refresh = ref(0);
const pageSize = 15;
const functionNodes = computed(() => b.value?.functionTree?.nodes ?? []);
const functionSummary = computed(() => b.value?.functionTree?.summary);
const reReviewScope = computed(() => b.value?.reReviewScope);
const scopeFeatureNames = computed(() => {
  const items = reReviewScope.value?.features ?? [];
  return items.slice(0, 4).map((item) => item.featurePoint).join("、") + (items.length > 4 ? ` 等 ${items.length} 个` : "");
});
const scopeUnitNames = computed(() => {
  const items = reReviewScope.value?.units ?? [];
  return items.slice(0, 3).map((item) => item.title).join("、") + (items.length > 3 ? ` 等 ${items.length} 个` : "");
});
const selectedFunction = computed(() => functionNodes.value.find((node) => node.featureId === selectedFeatureId.value));
const visibleRows = computed(() => {
  const term = reviewQuery.value.trim().toLowerCase();
  const rows = (b.value?.cases ?? []).filter(r => {
    const approved = r.decision === "approved";
    const inScope = scope.value === "all" || (scope.value === "approved" ? approved : !approved);
    const inFunction = !selectedFunction.value || selectedFunction.value.caseIds.includes(r.code);
    return inScope && inFunction && caseSearchText(r.code, r.definition).includes(term);
  });
  return sortByPriority(rows, prioritySort.value, (row) => row.definition);
});
const pageCount = computed(() =>
  Math.max(1, Math.ceil(visibleRows.value.length / pageSize)),
);
watch([reviewQuery, scope, selectedFeatureId, prioritySort], () => {
  reviewPage.value = 1;
  ids.value = [];
});
watch(pageCount, (n) => {
  reviewPage.value = Math.min(reviewPage.value, n);
});
const reviewed = computed(() => b.value?.cases.filter((r) => r.decision === "approved") ?? []);
const pendingCount = computed(() => (b.value?.cases.length ?? 0) - reviewed.value.length);
const gapCount = computed(() => b.value?.coverage.filter((unit) => unit.gap).length ?? 0);
const selectable = computed(() => visibleRows.value.filter(r => r.decision === "approved"));
const allSelected = computed(() => selectable.value.length > 0 && selectable.value.every(r => ids.value.includes(r.code)));
function selectAll() {
  ids.value = allSelected.value ? [] : selectable.value.map(r => r.code);
}
function reviewLabel(r: ReviewRow) {
  if (r.decision === "approved") return r.reviewSource === "two-rounds" ? "两轮评审通过" : r.reviewSource === "manual-confirm" ? "人工确认通过" : "已评审";
  return r.decision === "returned" ? "已退回" : "待评审";
}
const functionStateLabel: Record<string, string> = {
  covered: "已覆盖", pending: "待复核", uncovered: "未覆盖", excluded: "已排除",
};
const functionStateTone: Record<string, string> = {
  covered: "positive", pending: "warning", uncovered: "negative", excluded: "active",
};
const methodLabels: Record<string, string> = {
  equivalence_partition: "等价类划分",
  boundary_value: "边界值",
  decision_table: "判定表",
  flowchart: "流程图",
  state_transition: "状态迁移",
  scenario: "场景法",
  permission_matrix: "权限矩阵",
  error_guessing: "错误推测",
  pairwise: "配对组合",
  semantic_review: "文案语义核对",
  exact_text: "固定文案核对",
};
function selectFeature(featureId: string) {
  selectedFeatureId.value = featureId;
}
const canContinue = computed(() => b.value?.waiting && reviewed.value.length > 0 &&
  !pendingCount.value && !b.value.coverage.some(unit => unit.gap));
const reviewUpdates = watch(
  () => [p.space, p.ticket.id, p.ticket.status, p.revision, changed.value, refresh.value],
  async (_, __, cleanup) => {
    let ok = true;
    cleanup(() => (ok = false));
    try {
      const data = await loadReview(p.space, p.ticket);
      if (ok) {
        b.value = data;
        const key = p.space + ":" + p.ticket.id;
        const nodes = data.functionTree?.nodes ?? [];
        if (selectInitialized.value !== key) {
          selectedFeatureId.value = nodes.find((node) => node.state === "uncovered")?.featureId || nodes[0]?.featureId || "";
          selectInitialized.value = key;
        } else if (selectedFeatureId.value && !nodes.some((node) => node.featureId === selectedFeatureId.value)) {
          selectedFeatureId.value = "";
        }
        ids.value = ids.value.filter((id) =>
          data.cases.some((r) => r.code === id && r.decision === "approved"),
        );
      }
    } catch (e) {
      if (ok) err.value = (e as Error).message;
    }
  },
  { immediate: true },
);
onActivated(reviewUpdates.resume);
onDeactivated(reviewUpdates.pause);
async function storeApproved() {
  busy.value = true;
  err.value = notice.value = "";
  try {
    await saveApproved(
      p.space,
      p.catalog,
      p.ticket,
      (b.value?.cases ?? []).filter((r) => ids.value.includes(r.code)),
    );
    notice.value = "已将评审通过的版本保存到产品用例库。";
    ids.value = [];
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function edit(row?: ReviewRow, feature?: FunctionNode) {
  old.value = row;
  editorFeature.value = row ? undefined : feature;
  editor.value = row
    ? JSON.parse(JSON.stringify(row.definition))
    : {
        用例编号: "",
        用例标题: "",
        测试模块: feature?.featurePoint ?? "",
        需求依据: feature?.sourceRef ?? "",
        优先级: "中",
        备注: "",
      };
  err.value = "";
}
function startImport(feature?: FunctionNode) {
  importFeatureId.value = feature?.featureId || selectedFeatureId.value || functionNodes.value[0]?.featureId || "";
  importOpen.value = true;
  notice.value = "";
}
function importDone(message: string) {
  importOpen.value = false;
  notice.value = message;
  refresh.value++;
}
function closeEditor() {
  if (busy.value) return;
  editor.value = undefined;
  editorFeature.value = undefined;
}
async function act(action: "edit" | "revise" | "resume") {
  if (busy.value) return;
  busy.value = true;
  err.value = notice.value = "";
  try {
    if (action === "resume" && check.value && !(await check.value.check()))
      throw Error("请先完成执行前检查");
    if (
      action === "edit" &&
      (!editor.value?.["用例编号"] ||
        !editor.value["用例标题"] ||
        !editor.value["操作步骤"] ||
        !editor.value["预期结果"] ||
        !editor.value["需求依据"])
    )
      throw Error("请填写编号、标题、步骤、预期结果及验收依据");
    const draft = editor.value;
    if (action === "edit" && draft?.["测试数据方案"]) {
      draft["测试数据方案"] = draft["测试数据方案"].map(({ terminals, fallback_create, dataset, expected_count, share_read_only, ...item }: import("./casework").DataRequirement) => ({
        ...item,
        ...(terminals?.length ? { terminals } : {}),
        ...(item.mode === "select_or_create" ? { fallback_create } : {}),
        ...(dataset && (item.mode === "select" || item.mode === "select_or_create") ? { dataset, expected_count } : {}),
        ...(dataset && item.mode === "select" && share_read_only ? { share_read_only } : {}),
      }));
    }
    const rows =
      action === "edit"
        ? [{ code: editor.value!["用例编号"], definition: editor.value, token: old.value?.token ?? "", featureId: editorFeature.value?.featureId }]
        : [];
    const result = await decide(p.space, p.ticket, action, rows, action === "resume");
    ids.value = [];
    editor.value = undefined;
    editorFeature.value = undefined;
    notice.value =
      action === "revise"
        ? result?.mode === "incremental"
          ? "已提交增量复核：" + (result.scope || "仅复核本次修改和新增用例。")
          : "已提交首次完整评审。"
        : action === "resume"
          ? "已提交本轮执行。"
          : "用例已保存，待执行器重新评审。";
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

async function toggleSmoke(row: ReviewRow) {
  if (busy.value || b.value?.active) return;
  busy.value = true;
  err.value = notice.value = "";
  const target = !isSmoke(row.definition);
  try {
    await setCaseSmoke(p.space, p.ticket, row.code, target);
    notice.value = target
      ? `已将 ${row.code} 标记为冒烟用例，增量复核通过后生效。`
      : `已取消 ${row.code} 的冒烟标记，增量复核通过后生效。`;
    refresh.value++;
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

function openManualConfirm() {
  manualReason.value = "";
  manualError.value = "";
  manualOpen.value = true;
}

async function confirmManualReview() {
  if (manualBusy.value) return;
  if (!manualReason.value.trim()) {
    manualError.value = "请填写人工确认备注。";
    return;
  }
  manualBusy.value = true;
  manualError.value = "";
  try {
    const result = await manualConfirmReview(p.space, p.ticket, manualReason.value.trim());
    manualOpen.value = false;
    notice.value = `已人工确认通过评审，放行 ${result.cases?.length ?? pendingCount.value} 条用例、${result.gaps ?? gapCount.value} 项覆盖缺口。`;
    refresh.value++;
  } catch (e) {
    manualError.value = (e as Error).message;
  } finally {
    manualBusy.value = false;
  }
}
</script>
<template>
  <section class="ticket-case-body" aria-label="用例评审">
    <p v-if="err && !editor" class="error" role="alert">
      {{ err }} <button class="text-btn" @click="err = ''; refresh++">刷新</button>
    </p>
    <p v-if="notice && !editor" class="notice" role="status">{{ notice }}</p>
    <p v-if="!b && !err" class="muted" role="status">正在读取评审用例…</p>
    <template v-if="b">
      <div class="case-scope-bar">
        <div class="case-scopes" role="group" aria-label="评审范围">
          <button :aria-pressed="scope === 'all'" @click="scope = 'all'">全部用例 <span>{{ b.cases.length }}</span></button>
          <button :aria-pressed="scope === 'pending'" @click="scope = 'pending'">待评审 <span>{{ pendingCount }}</span></button>
          <button :aria-pressed="scope === 'approved'" @click="scope = 'approved'">已评审 <span>{{ reviewed.length }}</span></button>
        </div>
        <div class="case-utilities">
          <button v-if="b.coverage.length" class="case-utility" :aria-expanded="coverageOpen"
            aria-controls="case-coverage" @click="coverageOpen = !coverageOpen">
            <ListChecks :size="16" aria-hidden="true" />验收覆盖明细
          </button>
          <button v-if="functionNodes.length" class="btn small" :disabled="b.active" @click="startImport(selectedFunction)">
            <Upload :size="15" aria-hidden="true" />导入用例
          </button>
          <button class="btn small" :disabled="b.active" @click="edit(undefined, selectedFunction)"><Plus :size="15" aria-hidden="true" />补充用例</button>
        </div>
      </div>
      <section v-if="functionNodes.length" class="function-workspace" aria-label="功能树覆盖情况">
        <header class="function-workspace-head">
          <div>
            <h3>功能树与覆盖情况</h3>
            <small v-if="functionSummary">共 {{ functionSummary.total }} 个功能点 · 已覆盖 {{ functionSummary.covered }} · 待复核 {{ functionSummary.pending }} · 未覆盖 {{ functionSummary.uncovered }}<template v-if="functionSummary.excluded"> · 已排除 {{ functionSummary.excluded }}</template></small>
          </div>
          <button type="button" class="text-btn" :aria-pressed="!selectedFeatureId" @click="selectFeature('')">查看全部用例</button>
        </header>
        <div class="function-workspace-grid">
          <nav class="function-tree" aria-label="功能点列表">
            <div class="function-tree-list">
              <button v-for="node in functionNodes" :key="node.featureId" type="button"
                :aria-pressed="selectedFeatureId === node.featureId" @click="selectFeature(node.featureId)">
                <span><strong>{{ node.featurePoint }}</strong><code>{{ node.featureId }}</code></span>
                <span class="case-chip" :class="functionStateTone[node.state]">{{ functionStateLabel[node.state] }} · {{ node.caseIds.length }}</span>
              </button>
            </div>
          </nav>
          <div v-if="selectedFunction" class="function-detail">
            <div class="function-detail-head">
              <div><h4>{{ selectedFunction.featurePoint }}</h4><code>{{ selectedFunction.featureId }}</code></div>
              <span class="case-chip" :class="functionStateTone[selectedFunction.state]">{{ functionStateLabel[selectedFunction.state] }}</span>
            </div>
            <p v-if="selectedFunction.sourceRef" class="field-help">需求依据 · {{ selectedFunction.sourceRef }}</p>
            <ul v-if="selectedFunction.paths.length" class="function-paths">
              <li v-for="path in selectedFunction.paths" :key="path.key"><strong>{{ path.label }}</strong>{{ path.value }}</li>
            </ul>
            <p v-if="selectedFunction.state === 'uncovered' && selectedFunction.uncoveredReason" class="function-gap">未覆盖原因 · {{ selectedFunction.uncoveredReason }}</p>
            <div v-if="selectedFunction.linkedCases.length" class="function-cases">
              <strong>关联用例（{{ selectedFunction.linkedCases.length }}）</strong>
              <div><button v-for="item in selectedFunction.linkedCases" :key="item.code" type="button" class="text-btn"
                @click="reviewQuery = item.code">{{ item.code }} · {{ item.title }}</button></div>
            </div>
            <p v-else class="field-help">该功能点尚未关联用例。</p>
            <div class="case-utilities">
              <button type="button" class="btn small" :disabled="b.active" @click="startImport(selectedFunction)"><Upload :size="14" aria-hidden="true" />导入用例到该功能点</button>
              <button type="button" class="btn small" :disabled="b.active" @click="edit(undefined, selectedFunction)"><Plus :size="14" aria-hidden="true" />新增一条</button>
            </div>
          </div>
          <div v-else class="function-detail muted">选择左侧功能点查看覆盖要求，或点击「查看全部用例」恢复完整列表。</div>
        </div>
      </section>
      <section v-if="coverageOpen && b.coverage.length" id="case-coverage" class="case-coverage" aria-label="验收要点与覆盖情况">
        <h3>验收要点与覆盖情况</h3>
        <p v-if="b.coverageSummary" class="field-help">
          {{ b.coverageSummary.rules }} 条需求规则 · {{ b.coverageSummary.methods }} 类测试设计方法 ·
          已覆盖 {{ b.coverageSummary.coveredConditions }}/{{ b.coverageSummary.conditions }} 个条件
        </p>
        <dl v-for="u in b.coverage" :key="u.id">
          <dt>{{ u.title }}</dt>
          <dd v-if="u.points?.length"><ul>
            <li v-for="(point, i) in u.points" :key="i">
              {{ point.rule }} · {{ point.caseIds.join("、") || "尚未覆盖" }}
              <div v-if="point.methods?.length" class="coverage-methods">
                <strong>设计方法</strong>
                <div v-for="method in point.methods" :key="method.ruleId + '/' + method.method + '/' + method.itemId"
                  :class="{ 'method-missing': !method.caseIds.length }">
                  {{ methodLabels[method.method] || method.method }} · {{ method.condition }} → 预期 {{ method.expected }}
                  · {{ method.caseIds.length ? method.caseIds.join("、") : "尚未关联用例" }}
                </div>
              </div>
              <details v-if="point.dimensions?.length">
                <summary>查看 {{ point.dimensions.length }} 个场景的覆盖关系</summary>
                <div v-for="(scenario, index) in point.dimensions" :key="index">
                  {{ scenario.axis }} · {{ scenario.value }} → {{ scenario.caseIds.join("、") }}
                </div>
              </details>
            </li>
          </ul></dd>
          <dd v-else>{{ u.caseIds.join("、") || (u.excluded ? "已说明排除依据" : "尚未覆盖") }}</dd>
        </dl>
      </section>
      <div v-if="b.waiting || pendingCount > 0" class="review-next">
        <div v-if="pendingCount > 0 && reReviewScope" class="review-scope-summary"
          :class="{ unavailable: !reReviewScope.available, full: reReviewScope.mode === 'initial-full' }">
          <div class="review-scope-title">
            <strong>{{ reReviewScope.mode === "incremental" ? (reReviewScope.frozen ? "正在按冻结范围复核" : "本次增量复核范围") : reReviewScope.mode === "initial-full" ? "首次完整评审" : "暂不能增量复核" }}</strong>
            <span v-if="reReviewScope.baselineVersion" class="case-chip active">基线 v{{ reReviewScope.baselineVersion }}</span>
          </div>
          <p>{{ reReviewScope.summary }}</p>
          <p v-if="reReviewScope.features.length" class="review-scope-detail"><span>功能点</span>{{ scopeFeatureNames }}</p>
          <p v-if="reReviewScope.units.length" class="review-scope-detail"><span>需求章节</span>{{ scopeUnitNames }}</p>
        </div>
        <PreflightPanel v-if="canContinue" ref="check" :space="space" :project-id="ticket.projectId"
          :product-id="ticket.productId" :agent-id="ticket.agentId" :environments="ticket.testEnvironments ?? []" />
        <div class="case-utilities">
          <button v-if="pendingCount > 0 || gapCount > 0" class="btn small" :disabled="busy || b.active" @click="openManualConfirm">人工确认通过</button>
          <button v-if="pendingCount > 0" class="btn small" :disabled="busy || b.active || !reReviewScope?.available" @click="act('revise')">
            {{ reReviewScope?.mode === "initial-full" ? "提交首次完整评审" : "提交增量复核" }}
          </button>
          <button v-if="canContinue" class="btn primary small" :disabled="busy || b.active" @click="act('resume')">继续执行</button>
        </div>
      </div>
      <template v-if="b.cases.length">
        <div class="case-list-tools">
          <label class="search"><Search :size="16" aria-hidden="true" />
            <input type="search" v-model="reviewQuery" aria-label="筛选评审用例" placeholder="搜索编号、标题、步骤或预期" />
          </label>
          <label class="case-select"><ArrowUpDown :size="15" aria-hidden="true" />
            <select v-model="prioritySort" aria-label="用例优先级排序">
              <option value="default">默认顺序</option>
              <option value="high">优先级：高到低</option>
              <option value="low">优先级：低到高</option>
            </select>
          </label>
          <button class="btn small case-main-action" :disabled="busy || !ids.length" @click="storeApproved">
            <Archive :size="15" aria-hidden="true" />将所选用例入库（{{ ids.length }}）
          </button>
        </div>
        <table class="ticket-case-table review-table" aria-label="用例评审清单">
          <thead><tr>
            <th scope="col" class="case-check-cell"><label><input type="checkbox" :checked="allSelected"
              :indeterminate="ids.length > 0 && !allSelected" :disabled="!selectable.length" @change="selectAll"
              aria-label="选择当前筛选范围全部已评审用例" title="选择当前筛选范围全部已评审用例" />
              <span>全选当前范围已评审用例</span></label></th>
            <th scope="col">用例名称 / 编号</th><th scope="col">优先级</th><th scope="col" class="case-status-cell">评审状态</th>
            <th scope="col" class="case-action-cell">操作</th>
          </tr></thead>
          <tbody><tr v-for="r in visibleRows.slice((reviewPage - 1) * pageSize, reviewPage * pageSize)"
            :key="r.code" :class="{ picked: ids.includes(r.code) }">
            <td class="case-check-cell"><input v-model="ids" type="checkbox" :value="r.code"
              :aria-label="'选择评审用例 ' + r.code" :disabled="r.decision !== 'approved'" /></td>
            <td class="case-name-cell"><span class="case-title">{{ r.definition["用例标题"] }}</span><code>{{ r.code }}</code></td>
            <td class="case-priority-cell"><span class="priority-badge" :class="priorityClass(r.definition)">{{ priorityLabel(r.definition) }}</span></td>
            <td class="case-status-cell"><span class="case-chip" :class="r.decision === 'approved' ? 'positive' : 'warning'">{{ reviewLabel(r) }}</span></td>
            <td class="case-action-cell"><div class="case-row-actions">
              <button class="text-btn" :aria-label="(b.active ? '查看 ' : '查看 / 修改 ') + r.code"
                @click="edit(r)">{{ b.active ? "查看" : "查看 / 修改" }}</button>
              <button v-if="!b.active" type="button" class="text-btn" :disabled="busy"
                :aria-label="(isSmoke(r.definition) ? '取消冒烟 ' : '标记冒烟 ') + r.code"
                @click="toggleSmoke(r)">{{ isSmoke(r.definition) ? "取消冒烟" : "标记冒烟" }}</button>
            </div></td>
          </tr></tbody>
        </table>
        <div v-if="!visibleRows.length" class="case-list-empty" role="status">
          <p>{{ reviewQuery ? "没有符合筛选条件的用例" : selectedFunction ? "该功能点尚未关联符合条件的用例" : scope === "pending" ? "没有待评审的用例" : "没有已评审的用例" }}</p>
          <button v-if="reviewQuery" class="text-btn" @click="reviewQuery = ''">清除搜索</button>
        </div>
        <div class="case-list-footer">
          <span>共 {{ visibleRows.length }} 条<template v-if="ids.length"> · 已选 {{ ids.length }} 条</template></span>
          <div v-if="pageCount > 1" class="case-pages">
            <button class="btn small" :disabled="reviewPage === 1" @click="reviewPage--">上一页</button>
            <span>{{ reviewPage }} / {{ pageCount }}</span>
            <button class="btn small" :disabled="reviewPage === pageCount" @click="reviewPage++">下一页</button>
          </div>
        </div>
      </template>
      <div v-else class="case-list-empty"><p>暂无可评审的用例。</p></div>
    </template>
    <TicketCaseImport v-if="importOpen && b" :space="space" :catalog="catalog" :ticket="ticket"
      :tree="b.functionTree" :initial-feature-id="importFeatureId"
      @close="importOpen = false" @done="importDone" />
    <Modal v-if="editor" :title="old ? (b?.active ? '查看用例' : '查看 / 修改用例') : '补充用例'" wide @close="closeEditor">
      <form @submit.prevent="!b?.active && act('edit')">
        <div class="modal-body form-body">
          <p v-if="editorFeature" class="field-help">将关联到功能点 · {{ editorFeature.featureId }} {{ editorFeature.featurePoint }}</p>
          <label class="field">用例编号<input v-model.trim="editor['用例编号']" :disabled="!!old || b?.active" /></label>
          <label class="field">优先级
            <select v-model="editor['优先级']" :disabled="b?.active">
              <option value="">未标注</option>
              <option value="高">高</option>
              <option value="中">中</option>
              <option value="低">低</option>
            </select>
          </label>
          <label v-for="k in fields" :key="k" class="field">{{ k }}
            <textarea :value="text(editor[k])" :readonly="b?.active" @input="editor[k] = ($event.target as HTMLTextAreaElement).value" />
          </label>
          <CaseDataPlan v-model="editor['测试数据方案']" :readonly="b?.active || busy" />
          <p v-if="err" class="error" role="alert">{{ err }}</p>
        </div>
        <footer class="modal-foot">
          <button type="button" class="btn" :disabled="busy" @click="closeEditor">{{ b?.active ? "关闭" : "取消" }}</button>
          <button v-if="!b?.active" class="btn primary" :disabled="busy" type="submit">保存待评审版本</button>
        </footer>
      </form>
    </Modal>
    <Modal v-if="manualOpen" title="人工确认通过评审" @close="!manualBusy && (manualOpen = false)">
      <form @submit.prevent="confirmManualReview">
        <div class="modal-body form-body">
          <p>你正在人工确认当前评审结果。平台将放行 <strong>{{ pendingCount }}</strong> 条待评审用例和 <strong>{{ gapCount }}</strong> 项覆盖缺口。</p>
          <p class="field-help">原始缺口仍保留在审计记录中。这些用例会标记为“人工确认通过”，不代表自动覆盖复核已经通过。</p>
          <label class="field">确认备注
            <textarea v-model="manualReason" maxlength="2000" rows="3" placeholder="填写人工确认依据，例如：已核阅现有用例和缺口，确认按当前范围进入测试。" />
          </label>
          <p v-if="manualError" class="error" role="alert">{{ manualError }}</p>
        </div>
        <footer class="modal-foot">
          <button type="button" class="btn" :disabled="manualBusy" @click="manualOpen = false">取消</button>
          <button type="submit" class="btn primary" :disabled="manualBusy">{{ manualBusy ? "确认中…" : "确认通过评审" }}</button>
        </footer>
      </form>
    </Modal>
  </section>
</template>
