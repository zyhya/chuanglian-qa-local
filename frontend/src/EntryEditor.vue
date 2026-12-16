<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ChevronRight } from "lucide-vue-next";
import SkillUpload from "./SkillUpload.vue";
import ProviderModelPicker from "./ProviderModelPicker.vue";
import Modal from "./Modal.vue";
import AccountInputs from "./AccountInputs.vue";
import { api, hostedPreview } from "./api";
import type { TestAccount } from "./tickets";
import {
  efforts, stageModelLabels,
  apiProviders, engineNames, isApiProvider, supportsAgent, runtimeNames, skillLabel, agentSkill, type AgentType, type ApiProtocol, type Engine, type WorkflowSkill,
  names,
  type Kind,
  type Catalog,
  type Entry,
  type EntryInput,
  type EnvironmentLoginEdit,
} from "./catalog";
const props = defineProps<{
  kind: Kind;
  catalog: Catalog;
  entry?: Entry;
  parent?: Entry;
  modelOptions?: string[];
  localServices?: AgentType[] | null;
  agentOptions?: AgentType[] | null;
  team?: boolean;
  uploadSkill?: (file: File) => Promise<WorkflowSkill>;
  save: (kind: Kind, data: EntryInput, id?: number, logins?: EnvironmentLoginEdit) => Promise<Entry>;
}>();
const emit = defineEmits<{ close: []; saved: [Entry]; refreshed: [] }>();
const name = ref(props.entry?.name ?? ""),
  enabled = ref(props.entry?.enabled ?? props.parent?.enabled ?? true);
const executionGroup = ref(props.entry?.executionGroup ?? '');
const description = ref(props.entry?.description ?? ""),
  code = ref(props.entry?.code ?? ""),
  effort = ref(props.entry?.effort ?? "");
const detecting = ref(false), detectionMessage = ref("");
async function refreshAgents() {
  detecting.value = true;
  detectionMessage.value = "";
  try {
    await api("runner/check", "POST");
    detectionMessage.value = "已重新检测部署机";
    emit("refreshed");
  } catch (e) {
    detectionMessage.value = e instanceof Error ? e.message : "检测失败";
  } finally { detecting.value = false; }
}
const stageRefreshMessage = ref("");
async function refreshStageModels() {
  if (detecting.value) return;
  const model = selectedExecutionModel.value;
  if (!model) return;
  stageRefreshMessage.value = "";
  if (isApiProvider(model.engine || "codex")) {
    refreshModels.value++;
    return;
  }
  if (hostedPreview) return;
  detecting.value = true;
  try {
    await api("runner/check", "POST");
    emit("refreshed");
    stageRefreshMessage.value = "已重新检测部署机，正在更新模型列表。";
  } catch (e) {
    stageRefreshMessage.value = e instanceof Error ? e.message : "模型列表刷新失败";
  } finally {
    detecting.value = false;
  }
}
const localOptions = computed<AgentType[]>(() => props.localServices ?? []);
const engine = ref<Engine | "">(props.entry?.engine || (props.entry ? "codex" : localOptions.value[0]) || ""), apiKey = ref("");
const baseUrl = ref(props.entry?.baseUrl || ""), protocol = ref<ApiProtocol>(props.entry?.protocol || "openai-responses");
const sameService = computed(() => props.entry?.engine === engine.value &&
  (engine.value !== "custom" || baseUrl.value.trim().replace(/\/+$/, "") === props.entry?.baseUrl));
const previousLocal = computed(() => {
  const saved = props.entry && (props.entry.engine || "codex");
  return saved && !isApiProvider(saved) && !localOptions.value.includes(saved) ? saved : undefined;
});
const selectionValid = ref(false);
const needsModel = computed(() => props.kind === "models" && (!engine.value || (props.team && isApiProvider(engine.value) && !selectionValid.value)));
const agents = computed<AgentType[]>(() => props.agentOptions ?? []);
const savedAgent = props.kind === "agents" && props.entry ? props.entry.agentType || "codex" : undefined;
const agentType = ref<AgentType | undefined>(savedAgent ?? agents.value[0]);
const checkingAgents = computed(() => props.agentOptions == null);
watch(agents, (options, before) => {
  if (!agentType.value && !before.length) agentType.value = options[0];
  else if (agentType.value && agentType.value !== savedAgent && !options.includes(agentType.value)) agentType.value = undefined;
});
const modelId = ref(props.entry?.modelId);
const models = computed(() => {
  const agent = agentType.value;
  return agent ? props.catalog.models.filter(m => (m.enabled || m.id === props.entry?.modelId)
    && supportsAgent(m.engine || "codex", agent, m.protocol)) : [];
});
watch(models, options => {
  if (options.some(m => m.id === modelId.value)) return;
  modelId.value = props.entry && agentType.value === savedAgent
    ? options.find(m => m.id === props.entry?.modelId)?.id
    : options.find(m => m.enabled)?.id;
}, { immediate: true, flush: "sync" });
const needsAgent = computed(() => props.kind === "agents" && (!agentType.value || !modelId.value));
const stageModels = ref<Record<string, number>>({ ...props.entry?.stageModels });
const stageCodes = ref<Record<string, string>>({ ...props.entry?.stageCodes });
const stageEfforts = ref<Record<string, string>>({ ...props.entry?.stageEfforts });
const discoveredModels = ref<string[]>([]);
const discoveryState = ref<"idle" | "loading" | "ready" | "error">("idle");
const discoveryError = ref("");
const refreshModels = ref(0);
const selectedExecutionModel = computed(() => models.value.find(model => model.id === modelId.value));
watch([selectedExecutionModel, () => props.modelOptions, refreshModels], async ([model], _, cleanup) => {
  discoveredModels.value = [];
  discoveryError.value = "";
  discoveryState.value = "idle";
  if (!model || props.kind !== "agents") return;
  const engine = model.engine || "codex";
  if (!isApiProvider(engine)) {
    discoveredModels.value = engine === "codex" ? [...(props.modelOptions || [])] : [];
    if (!props.team || ["opencode", "claude", "geminicli"].includes(engine)) {
      discoveredModels.value = [...new Set([...discoveredModels.value, ...props.catalog.models
        .filter(item => item.enabled && (item.engine || "codex") === engine)
        .map(item => item.code || "").filter(Boolean)])];
    }
    discoveryState.value = "ready";
    return;
  }
  if (!props.team) {
    discoveredModels.value = [...new Set(props.catalog.models.filter(item => item.enabled &&
      (item.engine || "codex") === engine && (item.baseUrl || "") === (model.baseUrl || ""))
      .map(item => item.code || "").filter(Boolean))];
    discoveryState.value = "ready";
    return;
  }
  const controller = new AbortController();
  cleanup(() => controller.abort());
  discoveryState.value = "loading";
  try {
    const result = await api("models/" + engine + "/options", "POST",
      { modelId: model.id, ...(engine === "custom" ? { baseUrl: model.baseUrl } : {}) }, controller.signal);
    if (controller.signal.aborted) return;
    if (!result.configured) throw new Error("执行模型尚未配置服务商密钥");
    if (result.manualEntryAllowed) throw new Error("该服务未提供模型列表，请在模型配置中维护可用模型");
    discoveredModels.value = (result.models || []).map((item: { id: string }) => item.id);
    discoveryState.value = "ready";
  } catch (error) {
    if (controller.signal.aborted) return;
    discoveryState.value = "error";
    discoveryError.value = (error as Error).message;
  }
}, { immediate: true });
function stageSelection(stage: string) {
  return stageCodes.value[stage] ? "code:" + stageCodes.value[stage]
    : stageModels.value[stage] ? "saved:" + stageModels.value[stage] : "";
}
function selectStage(stage: string, value: string) {
  delete stageModels.value[stage];
  delete stageCodes.value[stage];
  delete stageEfforts.value[stage];
  if (value.startsWith("code:")) stageCodes.value[stage] = value.slice(5);
  if (value.startsWith("saved:")) stageModels.value[stage] = Number(value.slice(6));
}
function changeExecutionModel() {
  stageModels.value = {};
  stageCodes.value = {};
  stageEfforts.value = {};
}
watch(agentType, (current, previous) => {
  if (previous && current !== previous) changeExecutionModel();
});
const selectedSkill = ref(agentSkill(props.catalog, props.entry)?.id);
const isDefault = ref(!!props.entry?.isDefault), uploadingSkill = ref(false);
function selectEngine() {
  code.value = "";
  if (isApiProvider(engine.value) && !props.team)
    code.value = props.entry?.engine === engine.value && props.entry.code || "demo-" + engine.value;
  selectionValid.value = false;
  effort.value = "";
  apiKey.value = "";
  baseUrl.value = engine.value === props.entry?.engine ? props.entry?.baseUrl || "" : "";
  protocol.value = engine.value === props.entry?.engine && props.entry.protocol || "openai-responses";
}
watch(localOptions, (options, before) => {
  if (props.kind !== "models" || isApiProvider(engine.value) || engine.value === previousLocal.value) return;
  if ((engine.value && !options.includes(engine.value)) || (!engine.value && !before.length && options.length)) {
    engine.value = engine.value ? "" : options[0] || "";
    selectEngine();
  }
});
function uploaded(skill: WorkflowSkill) {
  selectedSkill.value = skill.id;
  uploadingSkill.value = false;
}
const terminal = ref(props.entry?.terminal || "web"), environment = ref(props.entry?.environment || "测试环境"), endpointEntry = ref(props.entry?.entry || ""), device = ref(props.entry?.device || "");
const instructions = ref(props.entry?.instructions ?? ""),
  busy = ref(false),
  error = ref("");
const probePath=ref(props.entry?.probePath??"");
const manageAccounts = props.team && props.kind === "environments";
const accountInputs = ref<InstanceType<typeof AccountInputs>>();
const stored = ref<Omit<TestAccount,"password">[]>([]);
const removed = ref<[string,string][]>([]);
const revision = ref(0);
const reading = ref(Boolean(manageAccounts && props.entry));
onMounted(async () => {
  if (!reading.value || !props.entry) return;
  try {
    const data = await api("environments/" + props.entry.id + "/accounts");
    stored.value = data.accounts;
    revision.value = data.revision;
    reading.value = false;
  } catch (e) { error.value = (e as Error).message; }
});
function removeAccount(row: Omit<TestAccount,"password">) {
  stored.value = stored.value.filter(r => r !== row);
  removed.value.push([row.username, row.organization]);
}
async function submit() {
  if (busy.value || needsModel.value || needsAgent.value) return;
  busy.value = true;
  error.value = "";
  try {
    if (!name.value.trim()) throw new Error("请填写名称");
    const common = { name: name.value.trim(), enabled: enabled.value };
    const data =
      props.kind === "products" ? {...common, projectId: props.parent?.id, executionGroup: executionGroup.value.trim(), description: description.value.trim()}
        : props.kind === "environments" ? {...common, productId: props.parent?.id, terminal: terminal.value, environment: environment.value, entry: endpointEntry.value.trim(), device: device.value, probePath: ["native","miniapp"].includes(terminal.value) ? "" : probePath.value.trim()}
        : props.kind === "projects"
        ? { ...common, description: description.value.trim() }
        : props.kind === "models"
          ? { ...common, engine: engine.value || undefined, code: code.value.trim(), effort: effort.value,
              ...(engine.value === "custom" ? {baseUrl: baseUrl.value.trim(), protocol: protocol.value} : {}),
              ...(isApiProvider(engine.value) && props.team && apiKey.value ? {apiKey: apiKey.value.trim()} : {}) }
          : {
              ...common,
              modelId: modelId.value,
              stageModels: Object.fromEntries(Object.entries(stageModels.value).filter(([, id]) => !!id)),
              stageCodes: { ...stageCodes.value },
              stageEfforts: { ...stageEfforts.value },
              agentType: agentType.value,
              skillId: selectedSkill.value, isDefault: enabled.value && isDefault.value,
              instructions: instructions.value.trim(),
            };
    const input = accountInputs.value?.getInput();
    const row = await props.save(props.kind, data, props.entry?.id,
      input && { ...input, revision: revision.value, removed: removed.value });
    emit("saved", row);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <Modal
    :title="(entry ? '编辑' : '新建') + (kind === 'agents' ? '执行器' : names[kind])"
    @close="!busy && emit('close')"
  >
    <form @submit.prevent="submit">
      <div class="modal-body form-body">
        <label class="field"
          >{{ kind === 'agents' ? '执行器' : names[kind] }}名称<b> *</b
          ><input
            v-model="name"
            required
            maxlength="64"
            :placeholder="kind === 'agents' ? '例如：接口回归' : '填写' + names[kind] + '名称'"
        /></label>
        <template v-if="kind === 'products'">
          <label class="field">所属项目<input :value="parent?.name" readonly /></label>
          <label class="field">共享执行组<input v-model="executionGroup" maxlength="64" placeholder="选填，例如：教务共用测试库" /><small>共用测试数据的产品填写相同组名，业务测试将依次执行。</small></label>
          <label class="field">产品说明<textarea v-model="description" maxlength="500" /></label>
        </template>
        <template v-else-if="kind === 'environments'">
          <label class="field">所属产品<input :value="parent?.name" readonly /></label>
          <label class="field">测试端<select v-model="terminal"><option v-for="(name,key) in {admin:'管理后台',student:'学员端',teacher:'教师端',web:'Web',h5:'H5',miniapp:'小程序',native:'App',api:'API'}" :value="key" :key="key">{{name}}</option></select></label>
          <label class="field">环境名称<input v-model="environment" required maxlength="64" /></label>
          <label class="field">{{terminal==='miniapp'||terminal==='native'?'启动入口 / 体验版信息':'登录 / 服务地址'}}<input v-model="endpointEntry" required maxlength="2000" /></label>
          <label v-if="!['native','miniapp'].includes(terminal)" class="field">账号核验路径<input v-model.trim="probePath" maxlength="500" placeholder="例如 /api/me" /><small>支持同源、只读的 HTTP Basic 身份接口。网页登录、验证码等方式可在执行前人工确认。</small></label>
          <label class="field">设备及运行条件<textarea v-model="device" maxlength="500" placeholder="小程序体验版、系统/微信版本、设备等" /></label>
          <template v-if="manageAccounts">
            <p v-if="reading && !error" role="status">正在读取环境账号…</p>
            <div v-if="stored.length" class="env-account-list">
              <h4>已配置账号（{{ stored.length }}）</h4>
              <div v-for="a in stored" :key="JSON.stringify([a.username,a.organization])" class="env-account-row">
                <div><b>{{ a.username }}</b><small>{{ [a.role,a.organization].filter(Boolean).join(' · ') }}</small></div>
                <button type="button" class="text-btn" @click="accountInputs?.editAccount(a)">更新</button>
                <button type="button" class="text-btn danger" @click="removeAccount(a)">移除</button>
              </div>
            </div>
            <AccountInputs ref="accountInputs" environment-editor />
          </template>
        </template>
        <label v-else-if="kind === 'projects'" class="field"
          >项目说明<textarea
            v-model="description"
            maxlength="500"
            placeholder="可选，例如项目覆盖的业务模块"
          />
        </label>
        <template v-else-if="kind === 'models'">
          <label class="field">模型服务<select v-model="engine" required @change="selectEngine">
            <option v-if="!engine" value="" disabled>请选择模型服务</option>
            <optgroup v-if="localOptions.length || previousLocal" :label="team ? '执行机本机凭据' : '示例本机凭据'">
              <option v-for="id in localOptions" :key="id" :value="id">{{ engineNames[id] }}</option>
              <option v-if="previousLocal" :value="previousLocal" disabled>{{ engineNames[previousLocal] }}（{{ localServices == null ? '检测中' : '当前设备未检测到' }}）</option>
            </optgroup>
            <optgroup label="服务商 API Key">
              <option v-for="id in apiProviders" :key="id" :value="id">{{ engineNames[id] }}</option>
            </optgroup>
          </select></label>
          <small v-if="team && localServices == null" class="field-help" role="status">正在检测部署设备的本机配置…</small>
          <small v-else-if="team && !localOptions.length" class="field-help">当前部署设备未检测到可用的本机配置，可选择服务商并填写 API Key。</small>
          <label v-if="engine === 'custom'" class="field">API 地址<b> *</b><input v-model="baseUrl" type="url" required maxlength="2000"
              placeholder="https://gateway.example.com/v1" @input="apiKey = ''; code = ''; selectionValid = false" />
            <small>填写服务商提供的基础地址（Base URL）。</small>
          </label>
          <label v-if="engine === 'codex' || engine === 'opencode' || engine === 'claude' || engine === 'geminicli'" class="field"
            >模型标识<input
              v-model.trim="code"
              :list="modelOptions?.length ? 'codex-model-options' : undefined"
              maxlength="128"
              pattern="(?:[A-Za-z0-9][A-Za-z0-9._:\/\-]*)?"
              placeholder="留空使用本机 CLI 默认模型"
            />
            <small>{{
              modelOptions?.length
                ? "可从本机 Codex 的模型清单选择，也可以填写模型 ID。"
                : "填写本机 CLI 可调用的模型标识，留空使用其默认配置。"
            }}</small>
          </label>
          <ProviderModelPicker v-else-if="isApiProvider(engine) && team" :key="engine" :provider="engine"
            v-model="code" v-model:api-key="apiKey" :model-id="sameService ? entry?.id : undefined"
            :base-url="baseUrl" :has-key="sameService && entry?.hasApiKey"
            :saved-code="sameService ? entry?.code : undefined" @valid="selectionValid = $event" />
          <label v-else-if="isApiProvider(engine)" class="field">可用模型（示例）
            <select v-model="code" required>
              <option :value="code">{{ code }}</option>
            </select>
          </label>
          <small v-else-if="engine === 'zcode'" class="field-help">使用执行机上 ZCode 已配置的模型和凭据。</small>
          <details v-if="engine === 'custom'" class="gateway-settings">
            <summary><ChevronRight :size="15" aria-hidden="true" />高级设置
              <small>可用于 {{ supportsAgent('custom', 'codex', protocol) ? 'Codex、ZCode' : 'ZCode' }}</small>
            </summary>
            <label class="field">网关接口格式<select v-model="protocol">
              <option value="openai-responses">OpenAI Responses</option>
              <option value="openai-chat-completions">OpenAI Chat Completions</option>
            </select>
              <small>对应网关文档中的 {{ protocol === 'openai-responses' ? 'POST /responses' : 'POST /chat/completions' }} 接口。</small>
            </label>
          </details>
          <datalist v-if="modelOptions?.length" id="codex-model-options">
            <option
              v-for="code in modelOptions"
              :key="code"
              :value="code"
            ></option>
          </datalist>
          <label v-if="engine === 'codex'" class="field"
            >推理强度<select v-model="effort">
              <option
                v-for="(label, value) in efforts"
                :value="value"
                :key="value"
              >
                {{ label }}
              </option>
            </select></label
          >
        </template>
        <template v-else>
          <label class="field">Agent<b> *</b>
            <select v-model="agentType" required :disabled="!agents.length">
              <option v-if="!agentType" disabled :value="undefined">{{ checkingAgents ? '正在检测部署机…' : agents.length ? '请选择 Agent' : '未检测到可用的 Agent' }}</option>
              <option v-if="savedAgent && !agents.includes(savedAgent)" :value="savedAgent" disabled>
                {{ runtimeNames[savedAgent] }}（{{ checkingAgents ? '检测中' : '当前部署机未检测到' }}）
              </option>
              <option v-for="id in agents" :key="id" :value="id">{{ runtimeNames[id] }}</option>
            </select>
          </label>
          <small v-if="!hostedPreview && !checkingAgents && !agents.length" class="field-help" role="status">请在部署机安装并配置 CLI，平台每 60 秒重新检测。</small>
          <small v-else-if="agents.length" class="field-help">{{ hostedPreview ? "静态示例使用模拟 Agent。" : "已按当前部署机安装的 Agent 自动获取。" }}</small>
          <div v-if="team && !hostedPreview" class="field-help">
            <button type="button" class="inline-action" :disabled="detecting" @click="refreshAgents">{{ detecting ? '正在检测…' : '重新检测 Agent' }}</button>
            <span role="status">{{ detectionMessage }}</span>
          </div>
          <label class="field"
            >执行模型<b> *</b
            ><select v-model="modelId" required :disabled="!models.length" @change="changeExecutionModel">
              <option disabled :value="undefined">请选择模型</option>
              <option
                v-for="m in models"
                :key="m.id"
                :value="m.id"
              >
                {{ m.name }}<template v-if="m.code"> · {{ m.code }}</template>{{ m.enabled ? "" : "（已停用）" }}
              </option>
            </select></label
          >
          <small v-if="agentType && !models.length" class="field-help">请在模型配置中启用与该 Agent 兼容的模型。</small>
          <details class="field">
            <summary>分阶段模型配置</summary>
            <small class="field-help">模型列表来自当前执行模型的服务商，推理强度默认沿用执行模型配置。</small>
            <small v-if="discoveryState === 'loading'" class="field-help">正在获取模型列表…</small>
            <small v-else-if="discoveryState === 'error'" class="field-help">{{ discoveryError }}</small>
            <small v-else-if="discoveryState === 'ready' && !discoveredModels.length" class="field-help">暂无可获取的模型列表，可继续使用继承或已保存的配置。</small>
            <button v-if="selectedExecutionModel && (isApiProvider(selectedExecutionModel.engine || 'codex') ||
              ((selectedExecutionModel.engine || 'codex') === 'codex' && !hostedPreview))"
              type="button" class="inline-action" :disabled="detecting || discoveryState === 'loading'"
              @click="refreshStageModels">{{ detecting ? '正在检测…' : '刷新模型列表' }}</button>
            <small v-if="stageRefreshMessage" class="field-help" role="status">{{ stageRefreshMessage }}</small>
            <label v-for="(label, stage) in stageModelLabels" :key="stage" class="field">
              {{ label }}
              <select :value="stageSelection(stage)" @change="selectStage(stage, ($event.target as HTMLSelectElement).value)">
                <option value="">继承执行模型</option>
                <option v-if="stageModels[stage]" :value="'saved:' + stageModels[stage]">
                  已保存 · {{ catalog.models.find(item => item.id === stageModels[stage])?.name || stageModels[stage] }}
                </option>
                <option v-if="stageCodes[stage] && !discoveredModels.includes(stageCodes[stage])" :value="'code:' + stageCodes[stage]">
                  {{ stageCodes[stage] }}（已保存）
                </option>
                <option v-for="model in discoveredModels.filter(item => stage !== 'defect_analysis' || !selectedExecutionModel ||
                  supportsAgent(selectedExecutionModel.engine || 'codex', 'codex', selectedExecutionModel.protocol))"
                  :key="model" :value="'code:' + model">{{ model }}</option>
              </select>
              <select v-if="stageCodes[stage] && selectedExecutionModel?.engine === 'codex'"
                v-model="stageEfforts[stage]" aria-label="阶段推理强度">
                <option :value="undefined">继承执行模型推理强度</option>
                <option v-for="(label, value) in efforts" :key="value" :value="value">{{ label }}</option>
              </select>
            </label>
          </details>
          <div class="skill-field">
            <label class="field">工作流 Skill<b> *</b>
              <select v-model="selectedSkill" required>
                <option v-for="s in catalog.skills" :value="s.id" :key="s.id">{{ skillLabel(s) }}</option>
              </select>
            </label>
            <button v-if="uploadSkill" type="button" class="inline-action" @click="uploadingSkill = true">上传 Skill</button>
          </div>
          <label class="field"
            >补充测试关注点<textarea
              v-model="instructions"
              maxlength="2000"
              placeholder="例如：优先验证审批状态与操作后的数据一致性。"
            />
          </label>
          <label class="executor-default"><input type="checkbox" v-model="isDefault" :disabled="!enabled || !!entry?.isDefault" />设为新提测单的默认执行器</label>
        </template>
        <label class="field"
          >状态<select v-model="enabled">
            <option :value="true" :disabled="parent?.enabled === false && !enabled">启用</option>
            <option :value="false">停用</option>
          </select></label
        >
        <p v-if="kind === 'models' && entry && !enabled && catalog.agents.some(a => a.modelId === entry!.id)" class="field-help">引用的执行器：{{ catalog.agents.filter(a => a.modelId === entry!.id).map(a => a.name + (a.enabled ? '（已启用）' : '（已停用）')).join('、') }}。请先调整已启用的执行器。</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </div>
      <footer class="modal-foot">
        <button
          type="button"
          class="btn"
          :disabled="busy"
          @click="emit('close')"
        >
          取消
        </button>
        <button class="btn primary" :disabled="busy || reading || needsModel || needsAgent">
          {{ busy ? "保存中…" : "保存" }}
        </button>
      </footer>
    </form>
  </Modal>
  <SkillUpload v-if="uploadingSkill && uploadSkill" :upload="uploadSkill" @close="uploadingSkill = false" @uploaded="uploaded" />
</template>

<style scoped>
.gateway-settings { border-top: 1px solid var(--line); }
.gateway-settings > summary { display:flex; align-items:center; flex-wrap:wrap; gap:6px; padding:10px 0; cursor:pointer; list-style:none; font-weight:600; }
.gateway-settings > summary::-webkit-details-marker { display:none; }
.gateway-settings[open] > summary svg { transform:rotate(90deg); }
.gateway-settings > summary small { margin-left:auto; font-weight:400; color:var(--secondary); }
</style>
