<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { CheckCircle2, FileImage, FileText, ListChecks, RefreshCw, Upload } from "lucide-vue-next";
import Modal from "./Modal.vue";
import PreflightPanel from "./PreflightPanel.vue";
import { api } from "./api";
import { priorityClass, priorityLabel } from "./caseMeta";
import { recordDemoBatch } from "./demoDossier";
import { demoReview, type Definition } from "./quality";
import type { Space, Ticket } from "./tickets";

type SelectedCase = {
  code: string;
  title: string;
  module: string;
  priority: string;
  smoke: boolean;
  featureIds: string[];
  lastResult: string;
  selectionTypes: ("direct" | "function" | "regression")[];
  reasons: string[];
};
type SelectionResult = {
  executable: boolean;
  items: { index: number; text: string; status: string; caseIds: string[]; reason: string }[];
  functions: { featureId: string; featurePoint: string; caseIds: string[]; reasons: string[] }[];
  cases: SelectedCase[];
  unmatched: { index: number; text: string; reason: string }[];
};
type SelectionView = {
  id: number;
  state: "analyzing" | "ready" | "failed" | "confirmed";
  error: string;
  checklist: string;
  files: { name: string; kind: string; mediaType?: string }[];
  result: SelectionResult;
  run: number | null;
};
const props = defineProps<{ ticketId: number; space: Space; demoTicket?: Ticket }>();
const emit = defineEmits<{ close: []; executed: [] }>();

const text = ref("");
const files = ref<FileList | null>(null);
const view = ref<SelectionView>();
const ticket = ref<Ticket>();
const error = ref("");
const busy = ref(false);
const preflightReady = ref(false);
const checks = ref<InstanceType<typeof PreflightPanel>>();
let timer: ReturnType<typeof setTimeout> | undefined;

const result = computed(() => view.value?.result);
const fileNames = computed(() => Array.from(files.value ?? []).map((file) => file.name));
const hasUnmatched = computed(() => Boolean(result.value?.unmatched?.length));
const canConfirm = computed(() =>
  view.value?.state === "ready" && result.value?.executable && !hasUnmatched.value &&
  preflightReady.value && !busy.value && Boolean(ticket.value?.productId),
);
const groups = computed(() => {
  if (!result.value) return [];
  const byCode = new Map(result.value.cases.map((item) => [item.code, item]));
  const seen = new Set<string>();
  const output = result.value.functions.map((fn) => {
    const cases = fn.caseIds.map((code) => byCode.get(code)).filter((item): item is SelectedCase => Boolean(item));
    cases.forEach((item) => seen.add(item.code));
    return { featureId: fn.featureId, featurePoint: fn.featurePoint, reasons: fn.reasons, cases };
  }).filter((group) => group.cases.length);
  const rest = result.value.cases.filter((item) => !seen.has(item.code));
  if (rest.length) output.push({ featureId: "", featurePoint: "直接关联与其他回归用例", reasons: [], cases: rest });
  return output;
});

function resetToForm() {
  if (timer) clearTimeout(timer);
  timer = undefined;
  view.value = undefined;
  error.value = "";
  preflightReady.value = false;
}

function schemaFiles(list: FileList | null) {
  return Array.from(list ?? []);
}

async function demoAnalyze() {
  const sourceTicket = props.demoTicket;
  if (!sourceTicket) throw Error("示例提测单不存在");
  const book = demoReview(sourceTicket);
  if (book.active) throw Error("当前示例提测单正在执行，请稍后。");
  const approved = book.cases.filter((row) => row.decision === "approved");
  const approvedCodes = new Set(approved.map((row) => row.code));
  const lines = text.value.split("\n").map((line) => line.trim()).filter(Boolean);
  for (const file of schemaFiles(files.value)) lines.push("上传清单：" + file.name);
  const items = [...new Set(lines)];
  if (!items.length) throw Error("请填写本次交付清单或选择清单文件");
  const nodes = (book.functionTree?.nodes ?? []).map((node) => ({
    ...node,
    caseIds: node.caseIds.filter((code) => approvedCodes.has(code)),
  }));
  const selected = new Map<string, { types: Set<string>; reasons: string[] }>();
  const functionGroups = new Map<string, { featureId: string; featurePoint: string; caseIds: Set<string>; reasons: string[] }>();
  const unmatched: { index: number; text: string; reason: string }[] = [];
  const publicItems: SelectionResult["items"] = [];
  items.forEach((line, index) => {
    const terms = line.split(/[\s,，、;；/]+/).map((value) => value.trim()).filter((value) => value.length >= 2);
    const matchedNodes = nodes.filter((node) => {
      const haystack = [node.featurePoint, ...node.paths.map((path) => path.value), ...node.linkedCases.map((item) => item.title)].join(" ");
      return terms.some((term) => haystack.toLowerCase().includes(term.toLowerCase()));
    });
    const direct = approved.filter((row) => {
      const search = [row.code, row.definition["用例标题"], row.definition["测试模块"], row.definition["操作步骤"], row.definition["预期结果"]].flat().join(" ");
      return terms.some((term) => search.toLowerCase().includes(term.toLowerCase()));
    }).map((row) => row.code);
    if (!matchedNodes.length && !direct.length) {
      unmatched.push({ index, text: line, reason: "提测清单未匹配到已评审功能点或用例" });
      publicItems.push({ index, text: line, status: "unmatched", caseIds: [], reason: "提测清单未匹配到已评审功能点或用例" });
      return;
    }
    const expanded = new Set<string>();
    for (const node of matchedNodes) {
      node.caseIds.forEach((code) => expanded.add(code));
      const group = functionGroups.get(node.featureId) ?? { featureId: node.featureId, featurePoint: node.featurePoint, caseIds: new Set<string>(), reasons: [] };
      node.caseIds.forEach((code) => group.caseIds.add(code));
      group.reasons.push("示例清单命中功能点");
      functionGroups.set(node.featureId, group);
    }
    for (const code of [...expanded, ...direct]) {
      const entry = selected.get(code) ?? { types: new Set<string>(), reasons: [] };
      if (direct.includes(code)) entry.types.add("direct");
      if (expanded.has(code)) entry.types.add("function");
      entry.reasons.push("示例清单命中");
      selected.set(code, entry);
    }
    publicItems.push({ index, text: line, status: "matched", caseIds: sorted([...new Set([...expanded, ...direct])]), reason: "示例清单命中" });
  });
  const cases: SelectedCase[] = approved.filter((row) => selected.has(row.code)).map((row) => {
    const entry = selected.get(row.code)!;
    return {
      code: row.code, title: String(row.definition["用例标题"] || row.code),
      module: String(row.definition["测试模块"] || ""),
      priority: String(row.definition["优先级"] || ""),
      smoke: String(row.definition["备注"] || "").startsWith("【冒烟】"),
      featureIds: nodes.filter((node) => node.caseIds.includes(row.code)).map((node) => node.featureId),
      lastResult: "待执行", selectionTypes: sorted([...entry.types]) as SelectedCase["selectionTypes"],
      reasons: entry.reasons,
    };
  });
  view.value = {
    id: Date.now(), state: "ready", error: "", checklist: items.join("\n"),
    files: [], result: {
      executable: cases.length > 0 && !unmatched.length, items: publicItems,
      functions: [...functionGroups.values()].map((group) => ({ ...group, caseIds: sorted([...group.caseIds]) })),
      cases, unmatched,
    }, run: null,
  };
  preflightReady.value = true;
}

function sorted<T extends string>(values: T[]) {
  return values.sort();
}

async function analyze() {
  if (busy.value) return;
  error.value = "";
  if (props.space === "demo") {
    busy.value = true;
    try {
      await demoAnalyze();
    } catch (e) {
      error.value = (e as Error).message;
    } finally {
      busy.value = false;
    }
    return;
  }
  const form = new FormData();
  form.append("text", text.value.trim());
  for (const file of schemaFiles(files.value)) form.append("files", file);
  busy.value = true;
  try {
    const created = await api("tickets/" + props.ticketId + "/delivery-selections", "POST", form) as SelectionView;
    view.value = created;
    poll(created.id);
  } catch (e) {
    error.value = (e as Error).message;
    view.value = undefined;
  } finally {
    busy.value = false;
  }
}

function poll(id: number) {
  if (timer) clearTimeout(timer);
  timer = setTimeout(async () => {
    try {
      const next = await api("tickets/" + props.ticketId + "/delivery-selections/" + id) as SelectionView;
      view.value = next;
      if (next.state === "analyzing") poll(id);
      else if (next.state === "failed") error.value = next.error || "选测分析失败，请重试。";
    } catch (e) {
      error.value = (e as Error).message;
    }
  }, 900);
}

async function confirm() {
  if (!view.value || !canConfirm.value) return;
  if (props.space === "demo") {
    const codes = result.value!.cases.map((item) => item.code);
    recordDemoBatch(props.demoTicket!, "execute", codes, { partial: true });
    emit("executed");
    emit("close");
    return;
  }
  if (!await checks.value?.check(true)) return;
  busy.value = true;
  error.value = "";
  try {
    await api("tickets/" + props.ticketId + "/delivery-selections/" + view.value.id + "/confirm", "POST");
    emit("executed");
    emit("close");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

const typeLabel: Record<string, string> = { direct: "直接命中", function: "功能点关联", regression: "关联回归" };

onMounted(async () => {
  if (props.space === "demo") ticket.value = props.demoTicket;
  else {
    try { ticket.value = await api("tickets/" + props.ticketId) as Ticket; }
    catch (e) { error.value = (e as Error).message; }
  }
});
onBeforeUnmount(() => { if (timer) clearTimeout(timer); });
</script>

<template>
  <Modal :title="'按提测清单选测 · QA-' + String(ticketId).padStart(4, '0')" wide @close="!busy && emit('close')">
    <div class="modal-body delivery-selection">
      <template v-if="!view || view.state === 'failed'">
        <p class="field-help">填写本次开发实际交付的功能、页面入口、接口及影响范围，可同时上传文字、Excel 或截图。截图先在本地 OCR 识别成文字，再交给 AI 匹配；AI 只从当前提测单已评审的用例中选择，平台再按功能点展开并校验。</p>
        <label class="field">本次提测清单
          <textarea v-model="text" rows="7" maxlength="24000" placeholder="例如：本次交付线索列表的线索专业字段编辑、列表展示和导出，其余功能尚未交付。" />
        </label>
        <label class="field file-input"><Upload :size="16" aria-hidden="true" />上传清单文件或截图
          <input type="file" multiple accept=".txt,.md,.markdown,.xlsx,.png,.jpg,.jpeg,.webp" @change="files = ($event.target as HTMLInputElement).files" />
        </label>
        <p v-if="fileNames.length" class="field-help">已选择：{{ fileNames.join("、") }}</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <div class="delivery-actions">
          <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
          <button type="button" class="btn primary" :disabled="busy" @click="analyze">
            <ListChecks :size="15" aria-hidden="true" />{{ busy ? "正在启动分析…" : "分析需要执行哪些用例" }}
          </button>
        </div>
      </template>

      <template v-else-if="view.state === 'analyzing'">
        <div class="analysis-progress" role="status">
          <RefreshCw :size="22" class="spin" aria-hidden="true" />
          <div><strong>正在分析提测清单</strong><p>模型会匹配已评审功能点、直接相关用例和关联回归用例。</p></div>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <div class="delivery-actions"><button type="button" class="btn" @click="emit('close')">后台分析，先关闭</button></div>
      </template>

      <template v-else>
        <div class="selection-summary" :class="{ incomplete: hasUnmatched }">
          <CheckCircle2 v-if="!hasUnmatched" :size="19" aria-hidden="true" />
          <div>
            <strong>{{ hasUnmatched ? "还有交付事项未匹配，需要补充清单" : "已生成智能选测范围" }}</strong>
            <p v-if="hasUnmatched">已匹配 {{ view.result.functions.length }} 个功能点、{{ view.result.cases.length }} 条用例；未匹配事项处理后才能执行。</p>
            <p v-else>本次清单命中 {{ view.result.functions.length }} 个功能点，将执行 {{ view.result.cases.length }} 条已评审用例。</p>
          </div>
        </div>

        <section class="checklist-review" aria-label="清单事项匹配结果">
          <h4>清单匹配结果</h4>
          <ul>
            <li v-for="item in view.result.items" :key="item.index" :class="item.status">
              <span>{{ item.text }}</span>
              <small v-if="item.status === 'matched'">{{ item.reason }} · {{ item.caseIds.length }} 条用例</small>
              <small v-else>{{ item.reason }}</small>
            </li>
          </ul>
        </section>

        <section v-for="group in groups" :key="group.featureId || group.featurePoint" class="selection-group">
          <header>
            <div><strong>{{ group.featurePoint }}</strong><code v-if="group.featureId">{{ group.featureId }}</code></div>
            <span class="case-chip active">{{ group.cases.length }} 条</span>
          </header>
          <p v-if="group.reasons.length" class="field-help">{{ group.reasons.join("；") }}</p>
          <ul class="selected-cases">
            <li v-for="item in group.cases" :key="item.code">
              <div class="selected-case-title"><span>{{ item.title }}</span><code>{{ item.code }}</code></div>
              <div class="selected-case-meta">
                <span class="priority-badge" :class="priorityClass({ 优先级: item.priority })">{{ priorityLabel({ 优先级: item.priority }) }}</span>
                <span v-if="item.smoke" class="case-kind smoke">冒烟</span>
                <span v-for="kind in item.selectionTypes" :key="kind" class="case-chip">{{ typeLabel[kind] }}</span>
                <small>最近结果：{{ item.lastResult }}</small>
              </div>
              <small v-if="item.reasons.length" class="selection-reason">{{ item.reasons.join("；") }}</small>
            </li>
          </ul>
        </section>

        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <PreflightPanel v-if="!hasUnmatched && ticket" ref="checks" :space="space" :project-id="ticket.projectId"
          :product-id="ticket.productId" :agent-id="ticket.agentId" :environments="ticket.testEnvironments ?? []"
          message-feedback @ready="preflightReady = $event" />
        <div class="delivery-actions">
          <button type="button" class="btn" :disabled="busy" @click="resetToForm">修改清单重新分析</button>
          <button type="button" class="btn primary" :disabled="!canConfirm" @click="confirm">
            {{ busy ? "提交中…" : "确认并执行这些用例" }}
          </button>
        </div>
      </template>
    </div>
  </Modal>
</template>

<style scoped>
.delivery-selection { display: grid; gap: 14px; max-height: 72vh; overflow: auto; }
.delivery-selection .field { margin: 0; }
.file-input { display: flex; align-items: center; gap: 8px; padding: 10px 12px; border: 1px dashed var(--line); border-radius: 8px; }
.file-input input { margin-left: auto; max-width: 65%; }
.delivery-actions { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 8px; padding-top: 4px; }
.analysis-progress, .selection-summary { display: flex; gap: 12px; align-items: flex-start; padding: 13px 14px; border: 1px solid #d5cff0; border-radius: 9px; background: #f7f5ff; }
.analysis-progress p, .selection-summary p { margin: 4px 0 0; color: var(--secondary); }
.selection-summary.incomplete { border-color: #efd0bd; background: #fff8f2; }
.spin { animation: delivery-spin 1.2s linear infinite; }
@keyframes delivery-spin { to { transform: rotate(360deg); } }
.checklist-review, .selection-group { border: 1px solid var(--line); border-radius: 9px; padding: 12px 14px; background: var(--surface); }
.checklist-review h4 { margin: 0 0 8px; }
.checklist-review ul, .selected-cases { margin: 0; padding: 0; list-style: none; display: grid; gap: 8px; }
.checklist-review li { display: flex; justify-content: space-between; gap: 12px; padding: 7px 9px; border-radius: 7px; background: var(--ground); }
.checklist-review li.unmatched { background: #fff1e9; color: #8a4522; }
.checklist-review li span { min-width: 0; overflow-wrap: anywhere; }
.checklist-review li small { flex: none; max-width: 55%; color: var(--secondary); }
.selection-group header { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.selection-group header code { margin-left: 8px; color: var(--secondary); }
.selected-cases { margin-top: 10px; }
.selected-cases > li { display: grid; gap: 6px; padding: 9px 10px; border-top: 1px solid var(--line); }
.selected-case-title { display: flex; justify-content: space-between; gap: 10px; font-weight: 550; }
.selected-case-title code { flex: none; color: var(--secondary); font-weight: 400; }
.selected-case-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.selected-case-meta small { color: var(--secondary); }
.selection-reason { color: var(--secondary); }
@media (prefers-reduced-motion: reduce) { .spin { animation: none; } }
</style>
