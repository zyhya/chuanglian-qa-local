<script setup lang="ts">
import { computed, ref, watch } from "vue";
import Modal from "./Modal.vue";
import type { Catalog } from "./catalog";
import type { Space, Ticket } from "./tickets";
import { priorityClass, priorityLabel } from "./caseMeta";
import { ticketImport, type FunctionTree, type TicketImportPreview, type TicketImportResult } from "./quality";

const props = defineProps<{
  space: Space;
  catalog: Catalog;
  ticket: Ticket;
  tree?: FunctionTree;
  initialFeatureId?: string;
}>();
const emit = defineEmits<{ close: []; done: [string] }>();
const file = ref<File>();
const featureId = ref(props.initialFeatureId || props.tree?.nodes[0]?.featureId || "");
const preview = ref<TicketImportPreview>();
const error = ref("");
const busy = ref(false);
const nodes = computed(() => props.tree?.nodes ?? []);
const blocking = computed(() => (preview.value?.conflict ?? 0) + (preview.value?.unmapped ?? 0));
const actions: Record<string, string> = {
  new: "新增",
  update: "更新待评审",
  unchanged: "跳过",
  merged: "合并已有",
  conflict: "冲突",
  unmapped: "功能点未匹配",
};
watch(featureId, () => {
  preview.value = undefined;
  error.value = "";
});
function choose(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0];
  preview.value = undefined;
  error.value = "";
  if (file.value) void inspect();
}
async function inspect() {
  const source = file.value;
  if (!source || busy.value) return;
  preview.value = undefined;
  error.value = "";
  busy.value = true;
  try {
    if (source.size > 8 * 1024 * 1024) throw Error("每个用例文件最大 8 MB");
    preview.value = await ticketImport(props.space, props.ticket, source, featureId.value) as TicketImportPreview;
  } catch (reason) {
    error.value = (reason as Error).message;
  } finally {
    busy.value = false;
  }
}
async function confirm() {
  const source = file.value;
  const current = preview.value;
  if (!source || !current || busy.value || blocking.value) return;
  busy.value = true;
  error.value = "";
  try {
    const result = await ticketImport(props.space, props.ticket, source, featureId.value, current.token) as TicketImportResult;
    emit("done", `已处理 ${result.total} 条，新增 ${result.added} 条，更新 ${result.updated} 条，跳过 ${result.skipped} 条，合并 ${result.merged} 条，功能关联 ${result.linked} 项。`);
  } catch (reason) {
    error.value = (reason as Error).message;
    preview.value = undefined;
  } finally {
    busy.value = false;
  }
}
function featureName(id: string) {
  return nodes.value.find((node) => node.featureId === id)?.featurePoint || id;
}
</script>

<template>
  <Modal title="导入补充用例" wide @close="!busy && emit('close')">
    <div class="modal-body form-body quality">
      <div class="ticket-card-head">
        <strong>导入目标 · {{ ticket.id ? `QA-${String(ticket.id).padStart(4, "0")}` : ticket.title }}</strong>
        <div class="template-links">
          <a href="/api/case-library/template?kind=ui" download class="text-btn">下载页面用例模板</a>
          <a href="/api/case-library/template?kind=api" download class="text-btn">下载接口模板</a>
        </div>
      </div>
      <label class="field">默认功能点
        <select v-model="featureId" :disabled="busy || !nodes.length">
          <option value="">请选择功能点</option>
          <option v-for="node in nodes" :key="node.featureId" :value="node.featureId">
            {{ node.featureId }} · {{ node.featurePoint }}
          </option>
        </select>
      </label>
      <p class="field-help">
        没有填写功能点的行归到所选功能点。文件也可包含「功能点编号」或「功能点」列，把同一批用例归到多个功能点。
        导入时会与当前提测单、同文件及产品用例库比对，按规范化内容自动去重。
      </p>
      <label class="field">用例文件
        <input type="file" accept=".xlsx,.csv,.json" :disabled="busy" @change="choose" />
      </label>
      <p v-if="busy" role="status">{{ preview ? "正在保存用例…" : "正在校验并去重…" }}</p>
      <p v-if="error" class="error" role="alert">{{ error }}<button v-if="file" class="text-btn" @click="inspect">重新预览</button></p>
      <template v-if="preview">
        <h3>去重预览</h3>
        <p role="status">
          共 {{ preview.total }} 条 · 新增 {{ preview.added }} · 更新 {{ preview.updated }} · 跳过 {{ preview.skipped }} · 合并 {{ preview.merged }}
          <template v-if="preview.conflict"> · 冲突 {{ preview.conflict }}</template>
          <template v-if="preview.unmapped"> · 功能点未匹配 {{ preview.unmapped }}</template>
        </p>
        <p v-if="blocking" class="error" role="alert">请先处理冲突或未匹配功能点的行，再确认导入。</p>
        <div class="import-preview">
          <table class="admin-table">
            <thead><tr><th>位置</th><th>用例</th><th>优先级</th><th>处理</th><th>功能点 / 原因</th></tr></thead>
            <tbody><tr v-for="row in preview.rows" :key="`${row.location}-${row.code}`">
              <td>{{ row.location }}</td>
              <td><strong>{{ row.title }}</strong><small>{{ row.code }}<template v-if="row.existingCode && row.existingCode !== row.code"> → {{ row.existingCode }}</template></small></td>
              <td><span class="priority-badge" :class="priorityClass({ 优先级: row.priority })">{{ row.priority || "未标注" }}</span></td>
              <td><span class="case-chip" :class="row.action === 'conflict' || row.action === 'unmapped' ? 'negative' : row.action === 'unchanged' ? 'positive' : 'warning'">{{ actions[row.action] || row.action }}</span></td>
              <td>{{ row.featureIds.map(featureName).join("、") || "—" }}<small v-if="row.reason">{{ row.reason }}</small></td>
            </tr></tbody>
          </table>
        </div>
        <small v-if="preview.total > preview.rows.length">预览显示前 {{ preview.rows.length }} 条，确认后处理全部 {{ preview.total }} 条。</small>
      </template>
    </div>
    <footer class="modal-foot">
      <button class="btn" :disabled="busy" @click="emit('close')">取消</button>
      <button class="btn primary" :disabled="busy || !preview || blocking > 0" @click="confirm">确认导入并待评审</button>
    </footer>
  </Modal>
</template>

<style scoped>
.template-links { display:flex; flex-wrap:wrap; gap:4px 16px; }
.import-preview { max-height:36vh; overflow:auto; border:1px solid var(--line); border-radius:7px; }
.import-preview table { min-width:760px; table-layout:auto; }
.import-preview th:nth-child(1), .import-preview td:nth-child(1) { width:76px; white-space:nowrap; }
.import-preview th:nth-child(2), .import-preview td:nth-child(2) { min-width:220px; }
.import-preview th:nth-child(3), .import-preview td:nth-child(3) { width:74px; white-space:nowrap; }
.import-preview th:nth-child(4), .import-preview td:nth-child(4) { width:104px; white-space:nowrap; }
.import-preview th:nth-child(5), .import-preview td:nth-child(5) { min-width:210px; }
.import-preview td { white-space:normal; overflow-wrap:anywhere; vertical-align:top; }
.import-preview small { display:block; margin-top:3px; color:var(--secondary); }
</style>
