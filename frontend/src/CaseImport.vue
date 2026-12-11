<script setup lang="ts">
import { ref } from "vue";
import Modal from "./Modal.vue";
import { importCases, type ImportPreview } from "./productCases";
import type { Catalog, Entry } from "./catalog";
import type { Space } from "./tickets";
const p = defineProps<{ space: Space; catalog: Catalog; product: Entry }>();
const emit = defineEmits<{ close: []; done: [string] }>();
const file = ref<File>(),
  preview = ref<ImportPreview>(),
  error = ref(""),
  busy = ref(false);
const actions = { added: "新增", updated: "更新", unchanged: "跳过" };
async function inspect() {
  const sheet = file.value;
  if (!sheet || busy.value) return;
  preview.value = undefined;
  error.value = "";
  busy.value = true;
  try {
    if (sheet.size > 8 * 1024 * 1024) throw Error("每个用例文件最大 8 MB");
    preview.value = await importCases(p.space, p.catalog, p.product.id, sheet);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function choose(e: Event) {
  file.value = (e.target as HTMLInputElement).files?.[0];
  preview.value = undefined;
  error.value = "";
  if (file.value) void inspect();
}
async function confirm() {
  if (!file.value || !preview.value || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const result = await importCases(
      p.space,
      p.catalog,
      p.product.id,
      file.value,
      preview.value.token,
    );
    emit(
      "done",
      `已导入「${p.product.name}」，新增 ${result.added} 条，更新 ${result.updated} 条，跳过 ${result.unchanged} 条。`,
    );
  } catch (e) {
    error.value = (e as Error).message;
    preview.value = undefined;
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <Modal title="导入产品用例" wide @close="!busy && emit('close')"
    ><div class="modal-body form-body quality">
      <div class="ticket-card-head">
        <strong>目标产品 · {{ product.name }}</strong>
        <div class="template-links" aria-label="下载 Excel 模板">
          <a href="/api/case-library/template?kind=ui" download class="text-btn">下载页面用例模板</a>
          <a href="/api/case-library/template?kind=api" download class="text-btn">下载接口及混合用例模板</a>
        </div>
      </div>
      <label class="field"
        >用例文件<input
          type="file"
          accept=".xlsx,.csv,.json"
          :disabled="busy"
          @change="choose"
      /></label>
      <p class="field-help">
        可直接上传工作流 Skill 导出的 Excel，也支持 UTF-8 CSV 和用例 JSON。
        在「测试用例」表填写用例编号、用例标题、操作步骤和预期结果。冒烟用例的备注以「【冒烟】」开头。
      </p>
      <p class="field-help">
        接口用例填写「请求数据」和「响应数据」，混合表中的页面用例将这两列留空。
        同一产品按模块和用例编号匹配。内容有变化时保存新修订，已有套件会引用新修订。
      </p>
      <p v-if="busy" role="status">
        {{ preview ? "正在保存用例…" : "正在校验文件…" }}
      </p>
      <p v-if="error" class="error" role="alert">
        {{ error }}
        <button v-if="file" class="text-btn" @click="inspect">重新预览</button>
      </p>
      <template v-if="preview"
        ><h3>导入预览</h3>
        <p role="status">
          共 {{ preview.total }} 条 · 新增 {{ preview.added }} · 更新
          {{ preview.updated }} · 跳过 {{ preview.unchanged }}
        </p>
        <div class="import-preview">
          <table class="admin-table">
            <thead>
              <tr>
                <th>位置</th>
                <th>编号</th>
                <th>用例标题</th>
                <th>处理</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in preview.rows" :key="r.location">
                <td>{{ r.location }}</td>
                <td>{{ r.code }}</td>
                <td>{{ r.title }}</td>
                <td>{{ actions[r.action] }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <small v-if="preview.total > (preview.rows?.length ?? 0)"
          >预览显示前 {{ preview.rows?.length }} 条，确认后处理全部
          {{ preview.total }} 条。</small
        >
      </template>
    </div>
    <footer class="modal-foot">
      <button class="btn" :disabled="busy" @click="emit('close')">取消</button
      ><button
        class="btn primary"
        :disabled="busy || !preview"
        @click="confirm"
      >
        确认导入
      </button>
    </footer></Modal
  >
</template>
<style scoped>
.template-links {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
}
.import-preview {
  max-height: 30vh;
  overflow: auto;
}
.import-preview td {
  white-space: normal;
  word-break: break-word;
}
</style>
