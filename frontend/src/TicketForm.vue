<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { ArrowLeft, ArrowRight, ChevronDown, ClipboardList, Paperclip, Play, Plus, Save, SlidersHorizontal } from "lucide-vue-next";
import { api } from "./api";
import PreflightPanel from "./PreflightPanel.vue";
import { type Suite } from "./quality";
import { suiteOptions } from "./productCases";
import TicketPage from "./TicketPage.vue";
import EntryEditor from "./EntryEditor.vue";
import AttachmentPicker from "./AttachmentPicker.vue";
import Modal from "./Modal.vue";
import {
  clearTicketDraft, migrateTicketDraft, readServerDraft, readTicketDraft, saveServerDraft,
  saveTicketDraft, serverDraftAttachment, type DraftSubmission, type SavedTicketDraft,
  type ServerTicketDraft, type SubmissionStep,
} from "./ticketDraft";
import { createUuid } from "./uuid";
import {
  authNames,
  gitAddress,
  validateFiles,
  type Role,
  type Auth,
  type Attachment,
  type Upload,
} from "./materials";
import {
  availableAgents,
  agentSkill, runtimeNames, skillLabel, type AgentType, type WorkflowSkill, type ExecutorStatus,
  terminalNames,
  type Catalog,
  type Kind,
  type Entry,
  type EntryInput,
  type EnvironmentLoginEdit,
} from "./catalog";
import {
  blank,
  formatTicketTime,
  suites,
  testTypes,
  validateFields,
  type Fields,
  type TicketDraft,
  type Space,
  type Submitter,
} from "./tickets";
const props = defineProps<{
  space: Space;
  draftKey: string;
  resumeDraft?: boolean;
  draftId?: string;
  initial?: TicketDraft;
  submitter?: boolean;
  save: (f: Fields, uploads: Upload[], draft?: DraftSubmission) => Promise<void>;
  catalog: Catalog;
  canManageProjects?: boolean;
  saveEntry?: (kind: Kind, data: EntryInput, id?: number, logins?: EnvironmentLoginEdit) => Promise<Entry>;
  uploadSkill?: (file: File) => Promise<WorkflowSkill>;
  runnerProfiles?: ExecutorStatus[];
  agentOptions: AgentType[] | null;
}>();
const emit = defineEmits<{ close: []; draftSaved: [id: string]; validationError: [message: string] }>();
const fields = ref<TicketDraft>({
    ...blank,
    owner: props.space === "demo" ? "体验用户" : "",
    ...props.initial,
  }),
  busy = ref(false);
const steps = ["提测信息", "需求资料", "执行设置"] as const;
const step = ref<SubmissionStep>(0);
const form = ref<HTMLFormElement>();
const formError = ref("");
const draftLoading = ref(Boolean(props.resumeDraft));
const savingDraft = ref(false);
const storedDraft = ref<SavedTicketDraft>();
const draftRevision = ref<string>();
const serverDraft = ref<ServerTicketDraft>();
const draftFiles = ref<Attachment[]>([]);
const serverDraftId = props.space === "team" ? props.draftId || createUuid() : undefined;
const draftNotice = ref("");
const draftError = ref("");
const replaceDraft = ref(false);
const editingDraft = computed(() => Boolean(draftRevision.value && draftRevision.value === storedDraft.value?.revision));
const formBusy = computed(() => busy.value || savingDraft.value || draftLoading.value);
let restoringDraft = false;
const copiedMixed = fields.value.kind === "mixed";
if (copiedMixed) fields.value.kind = "";
const kindSelect = ref<HTMLSelectElement>();
const stress = ref({ concurrency: 5, requests: 100, ...props.initial?.stress });
fields.value.environmentIds ||= [];
fields.value.suiteIds ||= [];
const checks = ref<InstanceType<typeof PreflightPanel>>();
const productSuites = ref<Suite[]>([]);
const loadingSuites = ref(false);
const suiteError = ref("");
watch(() => fields.value.productId, async (id, previous, cleanup) => {
  let live = true;
  cleanup(() => { live = false; });
  if (previous !== undefined && !restoringDraft) fields.value.suiteIds = [];
  productSuites.value = [];
  suiteError.value = "";
  loadingSuites.value=Boolean(id);
  if (!id) return;
  try {
    const options: Suite[] = props.submitter
      ? await api(`submitter/products/${id}/suites`)
      : await suiteOptions(props.space, props.catalog, id);
    if (live) {
      productSuites.value = options;
      fields.value.suiteIds = (fields.value.suiteIds ?? []).filter(s => options.some(v => v.id === s && v.members.length));
    }
  } catch (e) { if (live) suiteError.value = (e as Error).message; }
  finally { if (live) loadingSuites.value=false; }
}, { immediate: true });
const memberIds = computed(() => productSuites.value.filter(s=>fields.value.suiteIds?.includes(s.id)).flatMap(s=>s.memberKeys??s.members));
const suiteCount = computed(() => new Set(memberIds.value).size);
fields.value.prototypeUrl ||= fields.value.requirements || "";
const uploads = ref<Upload[]>([]),
  retained = ref<Attachment[]>(props.initial?.attachments ?? []);
const authType = ref<Auth["type"] | "">(props.initial?.apiAuth?.type ?? "");
const header = ref(props.initial?.apiAuth?.header || ""),
  username = ref(""),
  secret = ref("");
const apiTests = computed(() => fields.value.kind === "api" || fields.value.kind === "stress");
function addFiles(role: Role, files: File[]) {
  const updated = [...uploads.value, ...files.map((file) => ({ role, file }))];
  try {
    validateFiles([...retained.value, ...draftFiles.value], updated);
    uploads.value = updated;
  } catch (e) {
    emit("validationError", (e as Error).message);
  }
}
function removeOld(id: string) {
  retained.value = retained.value.filter((a) => a.id !== id);
}
function removeNew(u: Upload) {
  uploads.value = uploads.value.filter((a) => a !== u);
}
function removeDraftFile(id: string) {
  draftFiles.value = draftFiles.value.filter(file => file.id !== id);
}
function draftFileHref(id: string) {
  return serverDraft.value ? serverDraftAttachment(serverDraft.value.id, id) : "";
}
const projects = computed(() =>
  props.catalog.projects.filter((p) => p.enabled),
);
const canMaintainCatalog = computed(() => props.canManageProjects && Boolean(props.saveEntry));
const selectedProject = computed(() => projects.value.find(p => p.id === fields.value.projectId));
const products = computed(() => {
  const project = selectedProject.value;
  return project ? props.catalog.products.filter(p => p.enabled && p.projectId === project.id) : [];
});
const selectedProduct = computed(() => products.value.find(p => p.id === fields.value.productId));
const productEnvironments = computed(() => {
  const product = selectedProduct.value;
  return product ? props.catalog.environments.filter(e => e.productId === product.id) : [];
});
const environments = computed(() => productEnvironments.value.filter(e => e.enabled));
const environmentRows = computed(() => canMaintainCatalog.value ? productEnvironments.value : environments.value);
const versionNames = ref<string[]>([]);
const versionError = ref("");
watch(() => fields.value.productId, async (id, _, cleanup) => {
  let current = true;
  cleanup(() => { current = false; });
  versionNames.value = [];
  versionError.value = "";
  if (!id) return;
  if (props.space === "demo") {
    versionNames.value = products.value.find(p => p.id === id)?.versions ?? [];
    return;
  }
  try {
    const names: string[] = await api(`${props.submitter ? "submitter/" : ""}products/${id}/version-names`);
    if (current) versionNames.value = names;
  } catch {
    if (current) versionError.value = "版本列表加载失败，可直接填写版本号。";
  }
}, { immediate: true });
const submitters = ref<Submitter[]>([]);
watch(() => props.space, async (space, _, cleanup) => {
  submitters.value = [];
  if (space !== "team" || props.submitter) return;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  try {
    const rows: Submitter[] = await api("submitter-options", "GET", undefined, controller.signal);
    if (!controller.signal.aborted) submitters.value = rows.filter(account => account.enabled);
  } catch (e) {
    if (!controller.signal.aborted) emit("validationError", (e as Error).message);
  }
}, { immediate: true });
watch(() => fields.value.submitterId, id => {
  const account = submitters.value.find(row => row.id === id);
  if (account) fields.value.owner = account.displayName;
});
const selectedEnvironments = computed(() => (fields.value.environmentIds ?? [])
  .flatMap(id => environments.value.filter(e => e.id === id)));
const apiEnvironment = computed(() => selectedEnvironments.value.find(e => e.terminal !== "miniapp" && e.terminal !== "native"));
watch(() => fields.value.projectId, () => {
  if (restoringDraft) return;
  fields.value.productId = undefined;
  fields.value.environmentIds = [];
});
watch(() => fields.value.productId, () => {
  if (!restoringDraft) fields.value.environmentIds = [];
});
const agents = computed(() => availableAgents(props.catalog));
const editor = ref<{ kind: "projects" | "products" | "environments" | "agents"; parent?: Entry; entry?: Entry }>();
const copiedProject =
  props.initial?.projectId ??
  projects.value.find((p) => p.name === props.initial?.project)?.id;
fields.value.projectId = projects.value.some((p) => p.id === copiedProject)
  ? copiedProject
  : undefined;
const attachmentProjectId = ref(copiedProject);
const chosenAgent = ref(agents.value.some(a => a.id === props.initial?.agentId));
fields.value.agentId = (chosenAgent.value ? props.initial?.agentId : undefined) ?? agents.value[0]?.id;
const selectedAgent = computed(() => agents.value.find(a => a.id === fields.value.agentId));
const selectedStatus = computed(() => props.runnerProfiles?.find(p => p.id === fields.value.agentId));
watch(agents, (options) => {
  if (!chosenAgent.value || !options.some(a => a.id === fields.value.agentId)) {
    chosenAgent.value = false;
    fields.value.agentId = options[0]?.id;
  }
});
const model = computed(() =>
  props.catalog.models.find(
    (m) =>
      m.id === agents.value.find((a) => a.id === fields.value.agentId)?.modelId,
  ),
);
function entrySaved(row: Entry) {
  const savedEditor = editor.value;
  editor.value = undefined;

  if (savedEditor?.kind === "environments" && row.productId === fields.value.productId) {
    const ids = fields.value.environmentIds ?? [];
    if (!row.enabled) fields.value.environmentIds = ids.filter(id => id !== row.id);
    else if (!savedEditor.entry && !ids.includes(row.id)) fields.value.environmentIds = [...ids, row.id];
  }
  if (!row.enabled) return;
  if (savedEditor?.kind === "projects") fields.value.projectId = row.id;
  if (savedEditor?.kind === "products" && row.projectId === fields.value.projectId) fields.value.productId = row.id;
  if (savedEditor?.kind === "agents") {
    chosenAgent.value = true;
    fields.value.agentId = row.id;
  }
}
async function showStep(target: SubmissionStep) {
  step.value = target;
  await nextTick();
  form.value?.querySelector<HTMLElement>(`[data-step-panel="${target}"] h3`)?.focus();
}

function validateBasics() {
  if (!fields.value.kind) throw new Error("请先选择测试类型");
  if (!fields.value.title.trim()) throw new Error("请填写提测标题");
  if (!selectedProject.value) throw new Error("请选择已启用的所属项目");
  if (!selectedProduct.value) throw new Error("请选择所属产品");
  if (!fields.value.version.trim()) throw new Error("请填写提测版本");
  if (!fields.value.owner.trim()) throw new Error("请填写提测人");
  if (!fields.value.scope.trim()) throw new Error("请填写变更及验收要点");
}

function validateLink(value: string | undefined, label: string) {
  if (!value?.trim()) return;
  try {
    const url = new URL(value);
    if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password) return;
  } catch {}
  throw new Error(label + "需要填写完整的 HTTP 或 HTTPS 地址");
}

function materialFields() {
  const attachments = retained.value.filter(a => a.role === "requirement" || apiTests.value);
  const saved = draftFiles.value.filter(a => a.role === "requirement" || apiTests.value);
  const files = uploads.value.filter(a => a.role === "requirement" || apiTests.value);
  validateFiles([...attachments, ...saved], files);
  if (attachments.length && attachmentProjectId.value !== fields.value.projectId)
    throw new Error("原单附件与所选项目不匹配，请移除后重新上传");
  validateLink(fields.value.prototypeUrl, "原型地址");
  gitAddress(fields.value.gitRepo?.trim() || "");
  if (!apiTests.value) return { attachments, saved, files };
  validateLink(fields.value.apiDocUrl, "接口文档地址");
  if (!fields.value.apiDocUrl?.trim() && ![...attachments, ...saved, ...files].some(a => a.role === "api"))
    throw new Error("请填写接口文档地址或上传接口文档");
  if (!authType.value) throw new Error("请选择鉴权方式，公开接口可选择无需鉴权");
  const auth: Auth = { type: authType.value };
  if (auth.type === "header") {
    auth.header = header.value.trim();
    if (!auth.header) throw new Error("请填写鉴权请求头名称");
  }
  if (auth.type === "basic") {
    auth.username = props.space === "demo" ? "demo" : username.value.trim();
    if (!auth.username) throw new Error("请填写鉴权用户名");
  }
  if (auth.type !== "none") {
    auth.secret = props.space === "demo" ? "example" : secret.value;
    if (!auth.secret.trim()) throw new Error("请填写鉴权凭据");
  }
  return { attachments, saved, files, auth };
}

async function moveTo(target: SubmissionStep) {
  if (formBusy.value || step.value === target) return;
  formError.value = "";
  let validating: SubmissionStep = 0;
  try {
    if (target > step.value) {
      validateBasics();
      if (target === 2) {
        validating = 1;
        materialFields();
      }
    }
    await showStep(target);
  } catch (error) {
    formError.value = (error as Error).message;
    if (step.value !== validating) await showStep(validating);
    if (!fields.value.kind) kindSelect.value?.focus();
  }
}

async function restoreDraft(draft: SavedTicketDraft | ServerTicketDraft) {
  restoringDraft = true;
  try {
    fields.value = {
      ...blank,
      ...draft.fields,
      owner: props.submitter ? props.initial?.owner ?? "" : draft.fields.owner,
    };
    const product = selectedProduct.value;
    if (!product) {
      fields.value.productId = undefined;
      fields.value.environmentIds = [];
      fields.value.suiteIds = [];
    } else {
      fields.value.environmentIds = (fields.value.environmentIds ?? []).filter(id => environments.value.some(e => e.id === id));
    }
    stress.value = { concurrency: 5, requests: 100, ...draft.fields.stress };
    authType.value = draft.fields.apiAuth?.type ?? "";
    header.value = draft.fields.apiAuth?.header ?? "";
    username.value = secret.value = "";
    retained.value = draft.fields.attachments ?? [];
    if ("files" in draft) {
      serverDraft.value = draft;
      draftFiles.value = draft.files;
      uploads.value = [];
    } else {
      uploads.value = draft.uploads;
      draftRevision.value = draft.revision;
    }
    attachmentProjectId.value = draft.attachmentProjectId;
    chosenAgent.value = agents.value.some(a => a.id === fields.value.agentId);
    if (!chosenAgent.value) fields.value.agentId = agents.value[0]?.id;
    formError.value = draftError.value = "";
    draftNotice.value = props.space === "team" && apiTests.value && authType.value && authType.value !== "none"
      ? "已恢复草稿，请在需求资料中重新填写鉴权凭据"
      : "已恢复草稿";
    step.value = !fields.value.kind || !product ? 0 : draft.step;
    await nextTick();
  } finally {
    restoringDraft = false;
  }
}

onMounted(async () => {
  try {
    if (props.space === "team") {
      if (props.draftId) await restoreDraft(await readServerDraft(props.draftId));
      else if (props.resumeDraft) {
        const migrated = await migrateTicketDraft(props.draftKey);
        if (migrated) {
          await restoreDraft(migrated);
          emit("draftSaved", migrated.id);
        } else draftNotice.value = "没有可恢复的本机草稿";
      }
      return;
    }
    storedDraft.value = await readTicketDraft(props.draftKey);
    if (props.resumeDraft && storedDraft.value) await restoreDraft(storedDraft.value);
    if (props.resumeDraft && !storedDraft.value) draftNotice.value = "当前浏览器没有可恢复的草稿";
  } catch (error) {
    if (props.resumeDraft) draftError.value = (error as Error).message;
  } finally {
    draftLoading.value = false;
  }
});

async function persistDraft(replace = false) {
  if (formBusy.value) return;
  savingDraft.value = true;
  draftError.value = "";
  try {
    // Save editable inputs only. Credentials belong to the submission, never the browser draft.
    const data = Object.fromEntries(
      Object.keys(blank).filter(key => key !== "apiAuth").map(key => [key, fields.value[key as keyof TicketDraft]]),
    ) as TicketDraft;
    const snapshot = JSON.parse(JSON.stringify({
      ...data,
      submitterId: fields.value.submitterId,
      stress: stress.value,
      apiAuth: authType.value ? { type: authType.value, header: header.value } : undefined,
      attachments: retained.value,
    })) as TicketDraft;
    const contents = {
      fields: snapshot,
      uploads: uploads.value.map(({ role, file }) => ({ role, file })),
      step: step.value,
      attachmentProjectId: attachmentProjectId.value,
    };
    if (serverDraftId) {
      const remote = serverDraft.value;
      if (props.draftId && !remote) throw new Error("请重新打开草稿后再保存");
      const saved = await saveServerDraft(
        remote?.id ?? serverDraftId, remote?.revision, contents, draftFiles.value.map(file => file.id),
      );
      serverDraft.value = saved;
      draftFiles.value = saved.files;
      uploads.value = [];
      draftNotice.value = "草稿已保存 · " + formatTicketTime(saved.savedAt);
      emit("draftSaved", saved.id);
      return;
    }
    const existing = storedDraft.value ?? await readTicketDraft(props.draftKey);
    if (existing && existing.revision !== draftRevision.value && !replace) {
      storedDraft.value = existing;
      replaceDraft.value = true;
      return;
    }
    const saved = await saveTicketDraft(props.draftKey, existing?.revision, contents);
    if (!saved) {
      storedDraft.value = await readTicketDraft(props.draftKey);
      throw new Error("草稿已在另一个页面更新，请恢复最新草稿后再保存");
    }
    storedDraft.value = saved;
    draftRevision.value = saved.revision;
    draftNotice.value = "草稿已保存到此浏览器 · " + formatTicketTime(saved.savedAt);
    replaceDraft.value = false;
  } catch (error) {
    draftError.value = (error as Error).message;
    replaceDraft.value = false;
  } finally {
    savingDraft.value = false;
  }
}

async function submit() {
  if (formBusy.value) return;
  if (step.value !== 2) {
    await moveTo((step.value + 1) as SubmissionStep);
    return;
  }
  busy.value = true;
  formError.value = "";
  let validating: SubmissionStep = 0;
  try {
    validateBasics();
    validating = 1;
    const { attachments, saved, files, auth } = materialFields();
    validating = 2;
    if (!selectedAgent.value) throw new Error("请选择可用的执行 Agent");
    if (!selectedEnvironments.value.length) throw new Error("请选择至少一个测试端环境");
    const submission = validateFields({
      ...fields.value,
      project: selectedProject.value!.name,
      target: apiEnvironment.value?.entry || "",
      apiAuth: auth,
      stress: stress.value,
      attachments,
    });
    if (!await checks.value?.check()) throw Error("请完成所选终端和执行器的执行前检查");
    const remote = serverDraft.value;
    await props.save(submission, files, remote && {
      id: remote.id, revision: remote.revision, fileIds: saved.map(file => file.id),
    });
    if (draftRevision.value) {
      await clearTicketDraft(props.draftKey, draftRevision.value).catch(() => {
        emit("validationError", "提测单已提交，浏览器未能清理草稿");
      });
    }
  } catch (error) {
    formError.value = (error as Error).message;
    if (step.value !== validating) await showStep(validating);
    if (!fields.value.kind) kindSelect.value?.focus();
  } finally {
    busy.value = false;
  }
}
function close() {
  if (!formBusy.value) emit("close");
}
</script>
<template>
  <TicketPage class="submission-page" :title="serverDraft || draftRevision || draftId ? '编辑草稿' : '新建提测单'" @close="close">
    <template #context>
      <span class="workspace-note" :class="{ demo: space === 'demo' }">
        {{ space === 'demo' ? '示例工作区 · 提交后模拟执行' : '团队工作区 · 提交后由所选执行器领取' }}
      </span>
    </template>
    <form ref="form" class="submission" novalidate @input="formError = ''" @submit.prevent="submit">
      <nav class="submission-steps" aria-label="提测步骤">
        <button v-for="(label, index) in steps" :id="'submission-step-' + index" :key="label"
          type="button" :disabled="formBusy" :aria-current="step === index ? 'step' : undefined"
          :aria-controls="'submission-panel-' + index" @click="moveTo(index as SubmissionStep)">
          <span aria-hidden="true">{{ index + 1 }}</span>{{ label }}
        </button>
      </nav>
      <div v-if="draftLoading || draftNotice || draftError || (storedDraft && !editingDraft)" class="draft-message">
        <div class="draft-message-text">
          <p v-if="draftLoading" role="status">正在读取草稿…</p>
          <p v-else-if="draftNotice" role="status">{{ draftNotice }}</p>
          <p v-if="draftError" class="submission-error" role="alert">{{ draftError }}</p>
          <p v-if="storedDraft && !editingDraft">草稿 · {{ storedDraft.fields.title || '未命名提测单' }} · {{ formatTicketTime(storedDraft.savedAt) }}</p>
        </div>
        <button v-if="storedDraft && !editingDraft" type="button" class="btn small" :disabled="formBusy"
          @click="restoreDraft(storedDraft)">恢复草稿</button>
      </div>
      <section v-show="step === 0 && !draftLoading" id="submission-panel-0" class="step-panel basic" data-step-panel="0"
        aria-labelledby="submission-step-0" :inert="formBusy">
          <h3 class="step-focus" tabindex="-1"><ClipboardList :size="18" />提测信息</h3>
          <div class="form-grid submission-intro">
            <label class="field">测试类型<b> *</b>
              <select ref="kindSelect" v-model="fields.kind" name="test-kind" required :disabled="busy"
                :aria-describedby="copiedMixed ? 'copied-kind-hint' : undefined">
                <option value="" disabled>请选择测试类型</option>
                <option v-for="(name, kind) in testTypes" :key="kind" :value="kind">{{ name }}</option>
              </select>
            </label>
            <label class="field">提测标题<b> *</b>
              <input v-model.trim="fields.title" :disabled="!fields.kind" required maxlength="100" placeholder="例如：订单退款流程回归" />
            </label>
          </div>
          <small v-if="copiedMixed" id="copied-kind-hint" class="field-help">原单同时包含页面和接口，本次提测只执行所选类型。</small>
          <div class="form-grid" :inert="!fields.kind">
            <div class="catalog-field">
              <label class="field"
                >所属项目<b> *</b>
                <select v-model="fields.projectId" required>
                  <option :value="undefined" disabled>
                    {{ projects.length ? "请选择所属项目" : "暂无可用项目" }}
                  </option>
                  <option v-for="p in projects" :key="p.id" :value="p.id">
                    {{ p.name }}
                  </option>
                </select></label
              >
              <button
                v-if="saveEntry"
                type="button"
                class="inline-action"
                @click="editor = { kind: 'projects' }"
              >
                <Plus :size="13" />新建项目
              </button>
            </div>
            <div class="catalog-field">
              <label class="field">所属产品<b> *</b>
                <select v-model="fields.productId" :disabled="!products.length" required>
                  <option :value="undefined" disabled>
                    {{ !selectedProject ? "请先选择所属项目" : products.length ? "请选择所属产品" : "该项目暂无可选产品" }}
                  </option>
                  <option v-for="p in products" :key="p.id" :value="p.id">{{ p.name }}</option>
                </select>
              </label>
              <button v-if="canMaintainCatalog" type="button" class="inline-action" :disabled="!selectedProject"
                @click="editor = { kind: 'products', parent: selectedProject }">
                <Plus :size="13" />新建产品
              </button>
            </div>
          </div>
          <div class="form-grid" :class="{ 'with-account': submitters.length }" :inert="!fields.kind">
            <label class="field">提测版本<b> *</b>
              <input v-model.trim="fields.version" list="product-version-options" required maxlength="80" placeholder="选择或输入版本号" />
              <datalist id="product-version-options"><option v-for="v in versionNames" :key="v" :value="v" /></datalist>
              <small v-if="versionError">{{ versionError }}</small>
            </label>
            <label class="field">提测人<b> *</b>
              <input v-model.trim="fields.owner" :readonly="submitter" required maxlength="64" placeholder="姓名" />
            </label>
            <label v-if="space === 'team' && submitters.length" class="field">提测人账号
              <select v-model="fields.submitterId">
                <option :value="undefined">暂不绑定</option>
                <option v-for="a in submitters" :key="a.id" :value="a.id">{{ a.displayName }} · {{ a.username }}</option>
              </select>
            </label>
          </div>
          <label class="field">变更及验收要点<b> *</b>
            <textarea v-model.trim="fields.scope" :disabled="!fields.kind" required maxlength="6000" rows="4"
              :placeholder="fields.kind === 'stress' ? '请写明压测接口、测试数据、业务成功条件和性能指标，如 P95 响应时间和错误率。' : '说明本次改了什么、需要验证哪些业务结果。'" />
          </label>
      </section>
      <section v-show="step === 1 && !draftLoading" id="submission-panel-1" class="step-panel materials" data-step-panel="1"
        aria-labelledby="submission-step-1" :inert="formBusy">
          <h3 class="step-focus" tabindex="-1"><Paperclip :size="18" />需求资料</h3>
          <div v-if="apiTests" class="api-docs">
            <h4>{{ fields.kind === "stress" ? "压测接口资料" : "接口测试资料" }}</h4>
            <label class="field"
              >接口文档地址或附件<b> *</b><input
                v-model.trim="fields.apiDocUrl"
                type="url"
                maxlength="2000"
                placeholder="填写接口文档链接，或上传文档"
            /></label>
            <AttachmentPicker
              role="api"
              label="上传接口文档"
              :retained="retained"
              :uploads="uploads"
              :draft-files="draftFiles"
              :draft-file-href="draftFileHref"
              @add="(files) => addFiles('api', files)"
              @remove-old="removeOld"
              @remove-new="removeNew"
              @remove-draft="removeDraftFile"
            />
            <div class="form-grid">
              <label class="field"
                >鉴权方式<b> *</b
                ><select v-model="authType" required>
                  <option value="" disabled>请选择鉴权方式</option>
                  <option v-for="(label, k) in authNames" :value="k" :key="k">
                    {{ label }}
                  </option>
                </select></label
              >
              <label v-if="authType === 'header'" class="field"
                >请求头名称<b> *</b
                ><input
                  v-model.trim="header"
                  maxlength="100"
                  required
                  placeholder="例如 X-API-Key"
              /></label>
              <label v-if="authType === 'basic' && space === 'team'" class="field"
                >鉴权用户名<b> *</b
                ><input
                  v-model.trim="username"
                  required
                  maxlength="256"
                  autocomplete="off"
              /></label>
              <label
                v-if="authType && authType !== 'none' && space === 'team'"
                class="field"
                >{{
                  authType === "basic"
                    ? "鉴权密码"
                    : authType === "cookie"
                      ? "Cookie 值"
                      : authType === "bearer"
                        ? "访问令牌"
                        : "请求头值"
                }}<b> *</b
                ><input
                  v-model="secret"
                  required
                  type="password"
                  maxlength="8192"
                  autocomplete="new-password"
                  placeholder="仅用于本次测试，复制提测时需重新填写"
              /></label>
            </div>
            <small
              v-if="authType && authType !== 'none' && space === 'demo'"
              class="field-help"
              >示例使用模拟凭据，真实鉴权信息在团队工作区填写。</small
            >
          </div>
          <label class="field"
            >原型地址<input
              v-model.trim="fields.prototypeUrl"
              type="url"
              maxlength="2000"
              placeholder="选填，填写可访问的原型链接"
          /></label>
          <AttachmentPicker
            role="requirement"
            label="上传需求附件"
            :retained="retained"
            :uploads="uploads"
            :draft-files="draftFiles"
            :draft-file-href="draftFileHref"
            @add="(files) => addFiles('requirement', files)"
            @remove-old="removeOld"
            @remove-new="removeNew"
            @remove-draft="removeDraftFile"
          />
          <p class="hint">每个附件最多 10 MB，每单最多 8 个，合计不超过 25 MB。<template v-if="space === 'team'">请确认执行机可访问原型和文档中的图片链接。</template></p>
          <details :open="!!(initial?.gitRepo || initial?.regressionScope)">
            <summary>代码仓库与历史回归 <ChevronDown :size="16" /></summary>
            <label class="field"
              >项目 Git 仓库地址<input
                v-model.trim="fields.gitRepo"
                maxlength="2000"
                placeholder="选填，支持 HTTPS 和 SSH 克隆地址"
            /></label>
            <label v-if="fields.gitRepo?.trim()" class="field">被测分支或提交号
              <input v-model.trim="fields.gitRef" maxlength="200" placeholder="选填，如 release/1.3 或完整提交号" />
              <small>留空时，缺陷分析使用仓库默认分支并记录实际提交号。</small>
            </label>
            <label class="field">历史影响及关联回归
              <textarea v-model="fields.regressionScope" maxlength="6000" placeholder="例如：新增直播课程，需验证班级关联、学员展示和直播学习，并回归原录播课程。" />
            </label>
          </details>
      </section>
      <section v-show="step === 2 && !draftLoading" id="submission-panel-2" class="step-panel settings" data-step-panel="2"
        aria-labelledby="submission-step-2" :inert="formBusy">
          <h3 class="step-focus" tabindex="-1"><SlidersHorizontal :size="18" />执行设置</h3>
          <fieldset v-if="fields.kind === 'stress'" class="stress">
            <legend>接口压测参数</legend>
            <div class="form-grid">
              <label class="field">并发数<b> *</b>
                <input v-model.number="stress.concurrency" type="number" min="1" max="50" step="1" required />
              </label>
              <label class="field">每场景请求总数<b> *</b>
                <input v-model.number="stress.requests" type="number" :min="stress.concurrency" max="10000" step="1" required />
              </label>
            </div>
            <p class="hint">每个场景同时发起 1–50 个请求。总请求数至少等于并发数，最多 10,000 次。</p>
            <p class="hint">{{ apiEnvironment ? "压测环境 · " + apiEnvironment.name + " · " + apiEnvironment.entry : "请选择 Web 或 API 测试环境" }}</p>
          </fieldset>
          <div class="field">
            <span>用例设计范围</span>
            <strong>全量用例</strong>
            <small>{{ fields.suite === "smoke"
              ? "先编写和评审冒烟用例。冒烟批次结束后，自动补齐并评审剩余用例。"
              : "先完成全量用例设计和评审，再进入测试执行。" }}</small>
          </div>
          <div class="form-grid">
          <label class="field">测试执行范围
            <select v-model="fields.suite">
              <option v-for="(v, k) in suites" :key="k" :value="k">{{ v }}</option>
            </select>
          </label>
          <div>
            <label class="field"
              >执行器<b> *</b
              ><select v-model="fields.agentId" required @change="chosenAgent = true">
                <option :value="undefined" disabled>请选择可用执行器</option>
                <option v-for="a in agents" :key="a.id" :value="a.id">
                  {{ a.name }}{{ a.isDefault ? "（默认）" : "" }}
                </option>
              </select></label
            >
            <small v-if="selectedStatus?.status === 'setup'" class="field-help">
              提交后等待执行器就绪 · {{ selectedStatus.reason }}
            </small>
            <button
              v-if="saveEntry && !agents.length"
              type="button"
              class="inline-action"
              @click="editor = { kind: 'agents' }"
            >
              新建 Agent
            </button>
          </div>
          </div>
          <details v-if="model" class="executor-details">
            <summary>查看模型与 Skill <ChevronDown :size="16" /></summary>
            <dl class="agent-info">
              <dt>Agent</dt><dd>{{ runtimeNames[selectedAgent?.agentType || "codex"] }}</dd>
              <dt>模型</dt><dd>{{ model.name }}{{ model.code ? "（" + model.code + "）" : "" }}</dd>
              <dt>Skill</dt><dd>{{ skillLabel(agentSkill(catalog, selectedAgent)) }}</dd>
            </dl>
          </details>
          <fieldset class="terminals">
            <legend>测试终端<b> *</b> <em>{{ selectedEnvironments.length ? '已选 ' + selectedEnvironments.length + ' 个' : '可多选' }}</em></legend>
            <p v-if="!selectedProduct" class="terminal-hint">选择所属产品后显示可用终端</p>
            <p v-else-if="!environments.length" class="terminal-hint">
              {{ canMaintainCatalog ? "该产品暂无可选的终端环境。" : "请先在项目管理中配置该产品的测试环境。" }}
            </p>
            <div v-for="e in environmentRows" :key="e.id" class="environment-row" :class="{ selected: fields.environmentIds?.includes(e.id) }">
              <label>
                <input type="checkbox" v-model="fields.environmentIds" :value="e.id" :disabled="!e.enabled" />
                <span>
                  <strong>{{ e.name }}{{ e.enabled ? "" : "（已停用）" }}</strong>
                  <small>#{{ e.id }} · {{ terminalNames[e.terminal || ""] || e.terminal }} · {{ e.environment }}</small>
                  <small v-if="!submitter">{{ e.entry }} · {{ e.testLoginCount || 0 }} 个环境账号</small>
                </span>
              </label>
              <button v-if="canMaintainCatalog" type="button" class="inline-action" :aria-label="'编辑终端环境 ' + e.name"
                @click="editor = { kind: 'environments', parent: selectedProduct, entry: e }">编辑</button>
            </div>
            <button v-if="canMaintainCatalog && selectedProduct" type="button" class="inline-action"
              @click="editor = { kind: 'environments', parent: selectedProduct }">
              <Plus :size="13" />新建终端环境
            </button>
          </fieldset>
          <fieldset v-if="fields.productId" class="suite-options quality"><legend>回归套件（选填）</legend>
            <p v-if="suiteError" role="alert">{{suiteError}}</p>
            <p v-else-if="loadingSuites" role="status">正在读取回归套件…</p>
            <p v-else-if="!productSuites.length" class="muted">该产品暂无回归套件。本次变更用例由执行器生成。</p>
            <label v-for="s in productSuites" :key="s.id" class="quality-option"><input type="checkbox" v-model="fields.suiteIds" :disabled="!s.members.length" :value="s.id" />{{s.name}} · v{{s.version}} · {{s.members.length?s.members.length+' 条':'空套件，待添加用例'}}</label>
            <small v-if="memberIds.length">已选 {{suiteCount}} 条，合并重复 {{memberIds.length-suiteCount}} 条。本次提测使用提交时的用例修订。</small>
          </fieldset>
          <PreflightPanel ref="checks" :space="space" :submitter="submitter" :project-id="fields.projectId" :product-id="fields.productId" :agent-id="fields.agentId" :environments="selectedEnvironments" message-feedback @validation-error="emit('validationError', $event)" />
      </section>
      <p v-if="formError" class="submission-error form-error" role="alert">{{ formError }}</p>
      <footer class="actions">
        <div class="action-group">
          <button v-if="step > 0" type="button" class="btn" :disabled="formBusy"
            @click="moveTo((step - 1) as SubmissionStep)"><ArrowLeft :size="15" aria-hidden="true" />上一步</button>
          <button v-else type="button" class="btn" :disabled="formBusy" @click="close">取消</button>
        </div>
        <div class="action-group">
          <button type="button" class="btn" :disabled="formBusy" @click="persistDraft()">
            <Save :size="16" aria-hidden="true" />{{ savingDraft ? "保存中…" : "保存草稿" }}
          </button>
          <button v-if="step < 2" type="button" class="btn primary" :disabled="formBusy"
            @click="moveTo((step + 1) as SubmissionStep)">
            下一步<ArrowRight :size="15" aria-hidden="true" />
          </button>
          <button v-else class="btn primary" type="submit" :disabled="formBusy">
            <Play :size="15" aria-hidden="true" />{{ busy ? "提交中…" : space === "demo" ? "提交示例提测" : "提交并排队" }}
          </button>
        </div>
      </footer>
    </form>
  </TicketPage>
  <Modal v-if="replaceDraft" title="替换草稿？" @close="!savingDraft && (replaceDraft = false)">
    <div class="modal-body">
      <p>当前浏览器已有草稿「{{ storedDraft?.fields.title || '未命名提测单' }}」。替换后将保存当前填写的内容和附件。</p>
    </div>
    <footer class="modal-foot">
      <button type="button" class="btn" :disabled="savingDraft" @click="replaceDraft = false">取消</button>
      <button type="button" class="btn primary" :disabled="savingDraft" @click="persistDraft(true)">替换草稿</button>
    </footer>
  </Modal>
  <EntryEditor
    v-if="editor && saveEntry"
    :kind="editor.kind"
    :parent="editor.parent"
    :entry="editor.entry"
    :catalog="catalog"
    :team="space === 'team'"
    :agent-options="agentOptions"
    :upload-skill="uploadSkill"
    :save="saveEntry"
    @close="editor = undefined"
    @saved="entrySaved"
  />
</template>

<style scoped>
.submission-page { max-width: 850px; }
.workspace-note { margin-left: auto; color: var(--muted); font-size: 13px; }
.workspace-note.demo { color: var(--accent); }
.submission {
  width: min(100%, 850px);
  margin-inline: auto;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
  box-shadow: 0 3px 9px #26385909;
  container-type: inline-size;
}
.submission-steps { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); border-bottom: 1px solid var(--line); padding-inline: 12px; }
.submission-steps button {
  display: flex; align-items: center; justify-content: center; gap: 8px;
  min-height: 56px; padding: 9px 6px; border-bottom: 2px solid transparent;
  font-size: 14px; font-weight: 560; color: var(--secondary);
}
.submission-steps button span {
  display: grid; place-items: center; flex: 0 0 24px; height: 24px;
  border-radius: 50%; font-size: 12px; background: var(--ground); color: var(--muted);
}
.submission-steps button[aria-current="step"] { color: var(--accent); border-bottom-color: var(--accent); font-weight: 680; }
.submission-steps button[aria-current="step"] span { background: var(--accent); color: #fff; }
.submission-steps button:enabled:hover { color: var(--accent); background: var(--ground); }
.step-panel, .api-docs { display: grid; gap: 16px; grid-template-columns: minmax(0, 1fr); }
.step-panel { padding: 24px clamp(18px, 4cqi, 32px); }
.step-focus { position: absolute; width: 1px; height: 1px; margin: -1px; overflow: hidden; clip-path: inset(50%); }
.draft-message {
  display: flex; align-items: center; justify-content: space-between; gap: 8px 14px; flex-wrap: wrap;
  padding: 10px clamp(18px, 4cqi, 32px); background: var(--ground); color: var(--secondary);
  border-bottom: 1px solid var(--line); font-size: 13px;
}
.draft-message-text { min-width: 0; overflow-wrap: anywhere; }
.draft-message p { margin: 0; }
.submission-error { color: #a52f42; }
.form-error { margin: 0 22px 12px; font-size: 14px; }
.basic .submission-intro { grid-template-columns: minmax(0, 1fr); }
.submission-intro > .field:first-child { max-width: 250px; }
h3, .inline-action, summary { display: flex; align-items: center; }
h3 { gap: 9px; font-size: 17px; margin: 0; line-height: 1.4; }
h3 svg { color: var(--accent); }
h4 { margin: 0; font-size: 15px; }
.field, legend { color: var(--ink); font-size: 14px; font-weight: 570; }
.field, fieldset, .catalog-field, .form-grid > * { min-width: 0; }
.field :is(input, select, textarea) { color: var(--ink); border-color: var(--line); }
.field :is(input[readonly], select:disabled) { background-color: var(--ground); }
.field input::placeholder, .field textarea::placeholder { color: #737f91; }
.field textarea { vertical-align: top; }
fieldset { margin: 0; padding: 0; border: 0; }
legend { padding: 0; margin-bottom: 7px; }
legend b { color: #a54a5f; }
legend em { font-size: 12px; color: var(--muted); font-style: normal; font-weight: 400; margin-left: 4px; }
.catalog-field { position: relative; }
.inline-action { gap: 3px; padding: 0; font-weight: 500; min-height: 24px; }
.inline-action:enabled:hover { text-decoration: underline; }
.catalog-field button { position: absolute; top: -2px; right: 0; }
.hint, .terminal-hint, .suite-options p, .suite-options small, .environment-row small, .agent-info {
  margin: 0; color: var(--muted); font-size: 13px; line-height: 1.6; overflow-wrap: anywhere;
}
.submission-intro select:required:invalid { border-color: var(--accent); }
.basic [inert] { opacity: .62; }
.field :is(input, textarea):disabled { background-color: var(--ground); }
.agent-info { display: grid; grid-template-columns: auto 1fr; gap: 3px 14px; padding: 10px 12px; background: var(--ground); border-radius: 8px; margin-top: 9px; }
.agent-info dd { color: var(--ink); margin: 0; }
.terminal-hint { padding: 12px; background: var(--ground); border-radius: 7px; }
.environment-row { display: flex; align-items: flex-start; gap: 8px; padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px; }
.environment-row.selected { background: #faf9ff; border-color: #b9aef5; }
.environment-row label { display: flex; flex: 1; gap: 9px; cursor: pointer; overflow-wrap: anywhere; font-size: 14px; }
.environment-row input { flex: none; margin: 3px 0; width: 16px; height: 16px; accent-color: var(--accent); }
.environment-row small, .suite-options small { display: block; }
.terminals > * + *, .suite-options > * + *, .stress .hint { margin-top: 7px; }
.terminals legend + *, .suite-options legend + * { margin-top: 0; }
.suite-options label { font-size: 14px; flex-wrap: nowrap; gap: 6px; overflow-wrap: anywhere; }
.suite-options p[role=alert] { color: #a54a5f; }
.settings :deep(.quality-check) { padding: 15px 0 0; border: 0; border-radius: 0; border-top: 1px solid var(--line); background: transparent; margin: 0; font-size: 14px; }
.settings :deep(.case-toolbar) { margin: 0; gap: 8px; }
.api-docs { padding-bottom: 16px; border-bottom: 1px solid var(--line); gap: 12px; }
.materials { gap: 12px; }
.materials :deep(.upload-label) { width: 100%; justify-content: center; min-height: 43px; background: #faf9ff; }
.materials :deep(.upload-label:hover) { background: var(--purple-soft); }
details { border-top: 1px solid var(--line); padding-top: 10px; }
summary { list-style: none; justify-content: space-between; cursor: pointer; font-size: 14px; font-weight: 570; padding: 4px 0; }
summary::-webkit-details-marker { display: none; }
summary:hover { color: var(--accent); }
details[open] svg { transform: rotate(180deg); }
details .field { margin-top: 12px; }
.submission :is(input, button, select, textarea, summary) { scroll-margin-top: 90px; }
.actions {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px;
  border-top: 1px solid var(--line); padding: 14px clamp(18px, 4cqi, 32px);
}
.action-group { display: flex; flex-wrap: wrap; gap: 8px; }
.actions .btn { min-height: 42px; }
@container (min-width: 680px) {
  .with-account { grid-template-columns: 1fr .8fr 1.1fr; }
}
@container (max-width: 440px) {
  .submission-steps { padding-inline: 5px; }
  .submission-steps button { flex-direction: column; gap: 3px; font-size: 13px; min-height: 60px; }
  .submission-steps button span { flex-basis: auto; width: 22px; height: 22px; }
  .submission .form-grid { grid-template-columns: minmax(0, 1fr); gap: 12px; }
  .step-panel { padding: 16px; gap: 14px; }
  .actions { padding: 10px 14px max(10px, env(safe-area-inset-bottom)); }
  .actions .btn { padding-inline: 9px; min-height: 40px; }
}
@media (max-width: 640px) {
  .workspace-note { width: 100%; margin-left: 0; }
}
</style>
