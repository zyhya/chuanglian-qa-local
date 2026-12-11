<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import RegressionForm from "./RegressionForm.vue";
import type { RegressionInput } from "./regression";
import Modal from "./Modal.vue";
import PreflightPanel from "./PreflightPanel.vue";
import { createUuid } from "./uuid";
import { formatId, states, type ExecutionMode, type ExecutionOptions, type Space, type TicketRow } from "./tickets";

const props = defineProps<{
  ticket: TicketRow;
  space: Space;
  load: () => Promise<ExecutionOptions>;
  regress: (input:RegressionInput) => Promise<void>;
  execute: (mode: ExecutionMode, target: string, requestId: string) => Promise<void>;
}>();
const emit = defineEmits<{close: []}>();
const options = ref<ExecutionOptions>(), mode = ref<ExecutionMode | "regression">("new");
const panel = ref<InstanceType<typeof RegressionForm>>();
const available = computed(()=> {
  const r = options.value?.regression;
  return r && "revision" in r ? r : undefined;
});
const busy = ref(false), error = ref("");
const alert = ref<HTMLElement>();
watch(error, message => {
  if (message) alert.value?.scrollIntoView({block:"nearest"});
}, {flush:"post"});
const checks = ref<InstanceType<typeof PreflightPanel>>();
const preflight = computed(() => mode.value === "retry-smoke" ? options.value?.smokeRetry?.preflight
  : mode.value === "continue" ? options.value?.preflight : undefined);
const keys = new Map<string, string>();
async function load() {
  error.value = "";
  try {
    options.value = undefined;
    options.value = await props.load();
    mode.value = options.value.smokeRetry && !options.value.manualRegression ? "retry-smoke"
      : options.value.canResume ? "continue" : available.value || props.ticket.sourceTicketId ? "regression" : "new";
  } catch (e) { error.value = (e as Error).message; }
}
async function submit() {
  const o = options.value;
  if (busy.value || !o || o.active || (mode.value === "continue" && !o.canResume)) return;
  const target = mode.value === "retry-smoke" ? o.smokeRetry?.target : o.target;
  if (!target) return;
  busy.value = true;
  error.value = "";
  try {
    if (mode.value === "regression") {
      const input = await panel.value?.prepare();
      if (!input) return;
      await props.regress(input);
      emit("close");
      return;
    }
    if (preflight.value && !await checks.value?.check(true)) return;
    const key = mode.value + "/" + target;
    const requestId = keys.get(key) ?? createUuid();
    keys.set(key, requestId);
    await props.execute(mode.value, target, requestId);
    emit("close");
  } catch (e) {
    error.value = (e as Error).message;
  } finally { busy.value = false; }
}
onMounted(load);
</script>
<template>
  <Modal title="手动执行" :wide="true" @close="!busy && emit('close')">
    <form novalidate @submit.prevent="submit">
      <div class="modal-body execution-choice">
        <p>{{ formatId(ticket.id) }} · {{ ticket.title }}</p>
        <fieldset class="modes" v-if="options" :disabled="busy || options.active">
          <legend>选择执行方式</legend>
          <label :class="{chosen:mode==='regression',unavailable:!available}">
            <input v-model="mode" type="radio" name="execution-mode" value="regression" :disabled="!available"/>
            <span><strong>复用已有用例回归</strong>
              <small>{{ options.regression && 'reason' in options.regression ? options.regression.reason : '创建关联新单，跳过需求解析和用例评审。' }}</small>
            </span>
          </label>
          <label :class="{ chosen: mode === 'retry-smoke', unavailable: !options.smokeRetry }">
            <input v-model="mode" type="radio" name="execution-mode" value="retry-smoke" :disabled="!options.smokeRetry">
            <span><strong>重跑未通过的冒烟用例</strong>
              <template v-if="options.smokeRetry">
                <small>保留 {{ options.smokeRetry.kept }} 条通过结果，补跑 {{ options.smokeRetry.remaining }} 条失败、阻塞或待执行用例。</small>
                <small v-if="options.smokeRetry.fullRegression">冒烟全部通过并完成对账后，自动继续完整回归。</small>
              </template>
              <small v-else>当前整单暂无可补跑的冒烟用例。</small>
            </span>
          </label>
          <label :class="{ chosen: mode === 'continue', unavailable: !options.canResume }">
            <input v-model="mode" type="radio" name="execution-mode" value="continue" :disabled="!options.canResume">
            <span><strong>继续最近批次</strong><small>{{ options.label }} · {{ states[options.status] }}</small>
              <small>{{ options.reason || options.description || '保留本批进度，接着处理未完成的工作。' }}</small></span>
          </label>
          <label v-if="!ticket.sourceTicketId" :class="{ chosen: mode === 'new' }">
            <input v-model="mode" type="radio" name="execution-mode" value="new">
            <span><strong>重新分析需求并执行</strong><small>保留历史记录，从需求及用例评审开始新一轮整单执行。</small></span>
          </label>
        </fieldset>
        <p v-else-if="!error" role="status">正在读取最近批次…</p>
        <fieldset class="config" v-if="available && mode==='regression'" :disabled="busy || options?.active">
          <RegressionForm ref="panel" :options="available" :version="ticket.version" :space="space" @error="error=$event"/>
        </fieldset>
        <PreflightPanel v-if="preflight" ref="checks" :space="space"
          v-bind="preflight" message-feedback @validation-error="error = $event" />
        <div v-if="error" ref="alert" class="error" role="alert">{{ error }} <button class="text-btn" type="button" @click="load">刷新批次</button></div>
      </div>
      <footer class="modal-foot">
        <button class="btn" type="button" :disabled="busy" @click="emit('close')">取消</button>
        <button class="btn primary" :disabled="busy || !options || options.active || (mode==='regression' && !available)">{{ busy ? '提交中…' : mode==='regression' ? '创建回归单并执行' : '确认执行' }}</button>
      </footer>
    </form>
  </Modal>
</template>
<style scoped>
.modes { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.execution-choice p {margin:0;overflow-wrap:anywhere;font-weight:600}
.execution-choice fieldset {min-width:0; margin: 1rem 0 0; padding: 0; border: 0; }
.execution-choice legend { margin-bottom: .5rem; font-weight: 600; }
.execution-choice label { display: flex; align-items: flex-start; gap: .65rem; padding: .85rem 1rem; font-size:14px; border: 1px solid var(--line); border-radius: 8px; cursor: pointer; }
.execution-choice label.chosen { border-color: var(--accent); background:#faf9ff; }
.execution-choice label.unavailable { cursor: default; color:var(--muted);background:var(--ground); }
.execution-choice input { width: auto; margin: .2rem 0 0; flex:none; accent-color:var(--accent); }
@media(max-width:620px){.modes{grid-template-columns:minmax(0,1fr)}.execution-choice label{padding:10px}}
.execution-choice small { display: block; margin-top: .25rem; color: var(--secondary); }
</style>
