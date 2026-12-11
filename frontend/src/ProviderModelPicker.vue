<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { RefreshCw } from "lucide-vue-next";
import { api } from "./api";
import { engineNames, supportsAgent, type ApiProvider } from "./catalog";

const props = defineProps<{ provider: ApiProvider; baseUrl?: string; modelId?: number; savedCode?: string; hasKey?: boolean }>();
const code = defineModel<string>({ required: true });
const apiKey = defineModel<string>("apiKey", { required: true });
const emit = defineEmits<{ valid: [boolean] }>();
const models = ref<{ id: string; name: string }[]>([]);
const state = ref<"loading" | "missing" | "ready" | "manual" | "error">("loading");
const message = ref("");
const refresh = ref(0);
const usingSavedCode = computed(() => !apiKey.value.trim() && !!props.savedCode && code.value === props.savedCode);
const validManualId = computed(() => /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/.test(code.value));
const valid = computed(() => {
  if (state.value === "manual") return validManualId.value;
  if (state.value === "ready") return models.value.some(m => m.id === code.value);
  return state.value !== "loading" && usingSavedCode.value;
});
watch(valid, value => emit("valid", value), { immediate: true, flush: "sync" });

watch([() => apiKey.value.trim(), () => props.baseUrl?.trim(), refresh], ([key, baseUrl], previousInput, cleanup) => {
  const controller = new AbortController();
  const previous = code.value || props.savedCode;
  const refreshing = key === previousInput?.[0] && baseUrl === previousInput?.[1];
  state.value = "loading";
  message.value = "";
  models.value = [];
  if (!refreshing) code.value = key ? "" : (props.savedCode || "");
  if (props.provider === "custom" && (!baseUrl || (!key && !props.hasKey))) {
    state.value = "missing";
    return;
  }
  const timer = window.setTimeout(async () => {
    try {
      const result = await api("models/" + props.provider + "/options", "POST",
        { modelId: props.modelId, apiKey: key || undefined, ...(props.provider === "custom" ? {baseUrl} : {}) }, controller.signal);
      if (controller.signal.aborted) return;
      if (!result.configured) { state.value = "missing"; return; }
      if (props.provider === "custom" && result.manualEntryAllowed) {
        state.value = "manual";
        return;
      }
      models.value = result.models;
      code.value = previous && models.value.some(m => m.id === previous) ? previous : "";
      state.value = "ready";
    } catch (e) {
      if (controller.signal.aborted) return;
      message.value = (e as Error).message;
      state.value = "error";
    }
  }, key ? 650 : 0);
  cleanup(() => { window.clearTimeout(timer); controller.abort(); });
}, { immediate: true, flush: "sync" });
</script>
<template>
  <label class="field">{{ provider === 'custom' ? 'API Key' : engineNames[provider] + ' API Key' }}
    <input v-model="apiKey" type="password" autocomplete="new-password" maxlength="1024"
      :placeholder="hasKey ? '已配置，留空沿用已保存的密钥' : provider === 'custom' ? '填写此 API 地址的密钥' : '填写密钥，或在服务端配置环境变量'" />
    <small v-if="provider !== 'custom'">填完后从此服务商获取模型。支持 {{ supportsAgent(provider, 'codex') ? 'Codex 和 ZCode' : 'ZCode' }} 执行器。</small>
  </label>
  <div>
    <label v-if="state === 'manual'" class="field">模型 ID<b> *</b>
      <input v-model.trim="code" required maxlength="128" placeholder="填写网关提供的模型 ID"
        :aria-invalid="!!code && !validManualId" aria-describedby="manual-model-hint" />
    </label>
    <label v-else class="field">可用模型<b> *</b>
      <select v-model="code" required :disabled="state !== 'ready' || !models.length">
        <option disabled value="">请选择模型</option>
        <option v-if="state !== 'ready' && usingSavedCode" :value="savedCode">{{ savedCode }}（已保存）</option>
        <option v-for="model in models" :key="model.id" :value="model.id">
          {{ model.name === model.id ? model.id : model.name + ' · ' + model.id }}
        </option>
      </select>
    </label>
    <div class="model-list-status">
      <small id="manual-model-hint" role="status">
        <template v-if="state === 'loading'">正在获取模型列表…</template>
        <template v-else-if="state === 'manual'">{{ code && !validManualId
          ? '请以字母或数字开头，可包含点、下划线、冒号、斜杠和连字符。' : '网关未提供模型列表，请按照服务商文档填写模型 ID。' }}</template>
        <template v-else-if="state === 'error'">{{ message }}</template>
        <template v-else-if="state === 'missing'">填写 API Key 后可选择模型。</template>
        <template v-else-if="!models.length">这把密钥当前没有可用模型。</template>
      </small>
      <button type="button" class="text-btn" :disabled="state === 'loading'" @click="refresh++">
        <RefreshCw :size="13" />刷新列表
      </button>
    </div>
  </div>
</template>
<style scoped>
.model-list-status { display:flex; align-items:baseline; justify-content:space-between; gap:8px; margin-top:4px; }
.model-list-status small { color:var(--secondary); }
.model-list-status button { flex-shrink:0; }
</style>
