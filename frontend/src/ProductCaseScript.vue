<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api } from "./api";
import type { Entry } from "./catalog";
import type { Revision } from "./quality";
import { demoCaseScriptKey } from "./productCases";
import type { Space } from "./tickets";
import Modal from "./Modal.vue";

type Binding = {
  environment: number;
  path: string;
  node: string;
  digest: string;
};

const p = defineProps<{ productId: number; revision: Revision; environments: Entry[]; space: Space }>();
const emit = defineEmits<{ close: []; saved: [message: string] }>();
const record = ref<Binding | null>(null);
const environmentId = ref(p.environments[0]?.id || 0);
const file = ref("");
const node = ref("");
const busy = ref(false);
const loaded = ref(false);
const error = ref("");
const endpoint = `products/${p.productId}/case-scripts/${p.revision.id}`;
const storageKey = demoCaseScriptKey(p.productId, p.revision.id);

onMounted(async () => {
  try {
    record.value = p.space === "demo" ? JSON.parse(localStorage.getItem(storageKey) || "null") : await api(endpoint);
    if (record.value) {
      environmentId.value = record.value.environment;
      file.value = record.value.path;
      node.value = record.value.node;
    }
    loaded.value = true;
  } catch (e) {
    error.value = (e as Error).message;
  }
});

async function save(enabled: boolean) {
  if (!loaded.value || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const body = { enabled, environmentId: environmentId.value, path: file.value.trim(), node: node.value.trim() };
    if (p.space === "demo") {
      if (enabled) localStorage.setItem(storageKey, JSON.stringify({
        environment: body.environmentId, path: body.path, node: body.node, digest: "",
      }));
      else localStorage.removeItem(storageKey);
    } else {
      await api(endpoint, "PUT", body);
    }
    emit("saved", enabled ? "已保存用例脚本绑定" : "已解除用例脚本绑定");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <Modal title="已审核脚本" :subtitle="String(revision.definition['用例编号']) + ' · 第 ' + revision.version + ' 版'"
    @close="!busy && emit('close')">
    <form @submit.prevent="save(true)">
      <div class="modal-body form-body">
        <p class="muted" v-if="space === 'demo'">示例仅保存绑定配置，执行结果使用模拟数据。</p>
        <p class="muted" v-else>保存时校验执行机已审核目录中的文件，并记录内容摘要。只在匹配的用例修订和测试环境中直跑。</p>
        <label class="field">测试环境
          <select v-model.number="environmentId" required>
            <option value="" disabled>请选择测试环境</option>
            <option v-for="env in environments" :key="env.id" :value="env.id">{{ env.name }}</option>
          </select>
        </label>
        <label class="field">脚本相对路径
          <input v-model.trim="file" placeholder="例如 crm/test_export.py" maxlength="300" required />
        </label>
        <label class="field">pytest 节点
          <input v-model.trim="node" placeholder="例如 test_export_limit" maxlength="200" required />
        </label>
        <small v-if="record?.digest" class="muted">当前文件摘要 {{ record.digest.slice(0, 12) }}</small>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </div>
      <footer class="modal-foot">
        <button v-if="record" type="button" class="btn" :disabled="busy" @click="save(false)">解除绑定</button>
        <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
        <button type="submit" class="btn primary" :disabled="busy || !loaded || !environmentId">保存绑定</button>
      </footer>
    </form>
  </Modal>
</template>
