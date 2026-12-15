<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { Plus } from "lucide-vue-next";
import { api } from "./api";
import type { Entry } from "./catalog";
import type { Space } from "./tickets";
import Modal from "./Modal.vue";
import ApiDataLibrary from "./ApiDataLibrary.vue";

type Dataset = {
  id: number;
  key: string;
  name: string;
  environmentId: number;
  locator: string;
  referenceCount: number | null;
  enabled: boolean;
  revision: number;
  currentEnvironment: boolean;
};

const p = defineProps<{ product: Entry; environments: Entry[]; space: Space; admin: boolean }>();
const rows = ref<Dataset[]>([]);
const form = ref<Dataset>();
const busy = ref(false);
const pageError = ref("");
const error = ref("");
const path = computed(() => `products/${p.product.id}/datasets`);
const demoKey = computed(() => `chuanglian.qa.demo.datasets.${p.product.id}`);
const envNames = computed(() => new Map(p.environments.map(row => [row.id, row.name])));

async function load() {
  busy.value = true;
  pageError.value = "";
  try {
    rows.value = p.space === "demo" ? JSON.parse(localStorage.getItem(demoKey.value) || "[]") : await api(path.value);
  } catch (e) {
    pageError.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

function open(row?: Dataset) {
  error.value = "";
  form.value = row ? { ...row } : {
    id: 0, name: "", key: "", locator: "", environmentId: p.environments[0]?.id ?? 0,
    referenceCount: null, enabled: true, revision: 0, currentEnvironment: true,
  };
}

async function save() {
  const row = form.value;
  if (!row || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const { id, currentEnvironment, ...fields } = row;
    if (p.space === "demo") {
      if (rows.value.some(item => item.id !== id && item.environmentId === row.environmentId && item.key === row.key))
        throw Error("当前环境已存在相同标识的数据集");
      const saved = { ...row, id: id || Math.max(0, ...rows.value.map(item => item.id)) + 1,
        currentEnvironment: true, revision: row.revision + 1 };
      const updated = [...rows.value.filter(item => item.id !== saved.id), saved];
      localStorage.setItem(demoKey.value, JSON.stringify(updated));
      rows.value = updated;
    } else {
      const saved: Dataset = await api(id ? path.value + "/" + id : path.value, id ? "PUT" : "POST", fields);
      rows.value = [...rows.value.filter(item => item.id !== saved.id), saved];
    }
    form.value = undefined;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="panel dataset-panel">
    <header class="dataset-toolbar">
      <h2>只读数据集</h2>
      <div>
        <button class="btn small" type="button" :disabled="busy" @click="load">刷新</button>
        <button class="btn primary small" type="button" :disabled="busy || !environments.length" @click="open()"><Plus :size="15" />新增数据集</button>
      </div>
    </header>
    <p v-if="pageError" class="error" role="alert">{{ pageError }}</p>
    <div v-else-if="rows.length" class="dataset-scroll">
      <table aria-label="产品测试数据集">
        <thead><tr><th>数据集</th><th>测试环境</th><th>定位条件</th><th>参考条数</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="row in rows" :key="row.id">
            <td><strong>{{ row.name }}</strong><br /><code>{{ row.key }}</code></td>
            <td>{{ envNames.get(row.environmentId) ?? '原测试环境' }}</td>
            <td>{{ row.locator }}</td>
            <td>{{ row.referenceCount?.toLocaleString("zh-CN") ?? "—" }}</td>
            <td>{{ !row.enabled ? "已停用" : row.currentEnvironment ? "已启用" : "环境待确认" }}</td>
            <td><button class="text-btn" type="button" :disabled="busy" @click="open(row)">编辑</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="muted">{{ busy ? "正在加载…" : environments.length ? "暂无数据集。登记已有测试样本的定位条件后，可供提测用例引用。" : "请先配置产品测试环境。" }}</p>
  </section>
  <ApiDataLibrary :product="p.product" :environments="p.environments" :space="p.space" :admin="p.admin" />
  <Modal v-if="form" :title="form.id ? '编辑数据集' : '新增数据集'" @close="!busy && (form = undefined)">
    <form @submit.prevent="save">
      <div class="modal-body form-body">
        <p v-if="form.id && !form.currentEnvironment" class="muted">测试环境已变更，保存前请核对定位条件在当前入口是否仍然适用。</p>
        <label class="field">数据集名称<input v-model.trim="form.name" maxlength="120" required /></label>
        <label class="field">数据集标识
          <input v-model.trim="form.key" maxlength="64" pattern="[A-Za-z][A-Za-z0-9_\-]*" placeholder="例如 crm-export-boundary" required />
          <small>在用例的测试数据方案中填写相同标识，并勾选只读共享。</small>
        </label>
        <label class="field">测试环境
          <select v-model.number="form.environmentId" required>
            <option v-for="env in environments" :key="env.id" :value="env.id">{{ env.name }}</option>
          </select>
        </label>
        <label class="field">定位条件<textarea v-model.trim="form.locator" maxlength="1000" placeholder="填写测试组织、批次标签等查询条件" required /></label>
        <label class="field">参考条数 <input type="number" min="0" :value="form.referenceCount"
          @input="form.referenceCount = ($event.target as HTMLInputElement).value ? ($event.target as HTMLInputElement).valueAsNumber : null" />
          <small>正式执行前会重新核验。</small>
        </label>
        <label><input v-model="form.enabled" type="checkbox" />启用数据集</label>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </div>
      <footer class="modal-foot">
        <button class="btn" type="button" :disabled="busy" @click="form = undefined">取消</button>
        <button class="btn primary" type="submit" :disabled="busy">保存</button>
      </footer>
    </form>
  </Modal>
</template>

<style scoped>
.dataset-panel { padding: 20px 24px; }
.dataset-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.dataset-toolbar h2 { margin: 0; font-size: 18px; }
.dataset-toolbar div { display: flex; gap: 8px; }
.dataset-scroll { overflow-x: auto; margin-top: 14px; }
table { width: 100%; min-width: 640px; border-collapse: collapse; }
th, td { padding: 12px; text-align: left; border-bottom: 1px solid var(--line); }
th { background: var(--ground); }
td:nth-child(3) { min-width: 180px; overflow-wrap: anywhere; white-space: pre-line; }
</style>
