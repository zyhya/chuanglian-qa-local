<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { Plus, Upload } from "lucide-vue-next";
import { api } from "./api";
import type { Entry } from "./catalog";
import type { Space } from "./tickets";
import Modal from "./Modal.vue";

type Endpoint = { method: string; path: string; query: Record<string, unknown>; body: Record<string, unknown>; resultPointer: string };
type Config = { key: string; name: string; environmentId: number; documentId: number | null; basePath: string;
  query: Endpoint; create: Endpoint | null; update: Endpoint | null; cleanup: Endpoint | null;
  idPointer: string; createIdPointer: string; fields: Record<string, string>; match: Record<string, unknown>;
  maxCreate: number; queryComplete?: boolean; idempotencyHeader?: string; scriptPath?: string; scriptDigest?: string; revision?: number };
type Candidate = { method: string; path: string; summary: string; queryFields?: string[]; bodyFields?: string[] };
type Doc = { id: number; name: string; reference: string; format: string; digest: string; candidates: Candidate[] };
type Capability = { id: number; key: string; revision: number; state: string; config: Config; currentEnvironment: boolean };
type Lock = { id: number; key: string; environment: number; ticket: number };
type State = { documents: Doc[]; capabilities: Capability[]; auth: { environmentId: number; currentEnvironment: boolean }[]; locks?: Lock[] };
const p = defineProps<{ product: Entry; environments: Entry[]; space: Space; admin: boolean }>();
const state = ref<State>({ documents: [], capabilities: [], auth: [] });
const busy = ref(false), error = ref(""), message = ref("");
const link = ref(""), linkName = ref("");
const edit = ref<Config>(), editingId = ref(0), json = ref(""), formError = ref("");
const history = ref<unknown>(), historyTitle = ref("");
const queryId = ref(0), queryParams = ref("{}"), queryResult = ref("");
const authEnv = ref(0), authMode = ref("bearer"), secret = ref("");
const actionHistory = ref<{id: number; state: string; action: string; record_id: string; resolution: string}[]>();
const historyCapability = ref(0), resolvingAction = ref(0);
const resolving = ref(0), resolutionNote = ref(""), resolutionConfirm = ref(false);
const actionId = ref(0), actionKind = ref("update"), actionRecord = ref(""), actionParams = ref("{}"), actionConfirm = ref(false);
const path = computed(() => "products/" + p.product.id + "/api-data");
const localKey = computed(() => "chuanglian.qa.demo.api-data." + p.product.id);
const envName = (id: number) => p.environments.find(e => e.id === id)?.name || "原环境";
const endpoint = (method = "GET", path = "/api/items"): Endpoint => ({ method, path, query: {}, body: {}, resultPointer: "/data" });
function template(): Config {
  return { key: "", name: "", environmentId: p.environments[0]?.id || 0, documentId: null, basePath: "",
    query: endpoint(), create: null, update: null, cleanup: null, idPointer: "/id", createIdPointer: "/id",
    fields: { "状态": "/status" }, match: { "状态": "${status}" }, maxCreate: 1,
    queryComplete: false, scriptPath: "", scriptDigest: "", idempotencyHeader: "" };
}
function persist() { if (p.space === "demo") localStorage.setItem(localKey.value, JSON.stringify(state.value)); }
async function load() {
  try {
    state.value = p.space === "demo" ? JSON.parse(localStorage.getItem(localKey.value) || '{"documents":[],"capabilities":[],"auth":[]}') : await api(path.value);
    authEnv.value ||= p.environments[0]?.id || 0;
  } catch (e) { error.value = (e as Error).message; }
}
async function task(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true; error.value = ""; message.value = "";
  try { await fn(); } catch (e) { error.value = (e as Error).message; } finally { busy.value = false; }
}
async function upload(ev: Event) {
  const input = ev.target as HTMLInputElement, file = input.files?.[0];
  if (!file) return;
  await task(async () => {
    if (file.size > 5 * 1024 * 1024) throw Error("文件不能超过 5 MB");
    if (p.space === "demo") {
      let candidates: Candidate[] = [], format = "reference";
      if (/\.(json|ya?ml)$/i.test(file.name)) {
        const d = JSON.parse(await file.text());
        if (!d.paths) throw Error("示例工作区请上传 OpenAPI JSON 或参考文档");
        format = "openapi";
        for (const [path, methods] of Object.entries(d.paths)) for (const [method, op] of Object.entries(methods as object))
          if (["get","post","put","patch","delete"].includes(method)) candidates.push({ method: method.toUpperCase(), path: path.replace(/\{(\w+)\}/g, "${$1}"), summary: (op as any).summary || "" });
      } else if (/\.har$/i.test(file.name)) {
        const d = JSON.parse(await file.text()); format = "har";
        candidates = (d.log?.entries || []).map((e: any) => ({ method: e.request.method, path: new URL(e.request.url).pathname, summary: "浏览器请求候选" }));
      }
      state.value.documents.unshift({ id: Date.now(), name: file.name, reference: "", format, digest: "demo", candidates }); persist();
    } else { const data = new FormData(); data.append("file", file); await api(path.value + "/documents", "POST", data); await load(); }
    message.value = "文档已添加，请核对候选接口。";
  });
  input.value = "";
}
async function addLink() {
  await task(async () => {
    const url = new URL(link.value);
    if (!["http:","https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw Error("请填写不含凭据和查询参数的 HTTP(S) 链接");
    if (!linkName.value.trim()) throw Error("请填写文档名称");
    if (p.space === "demo") { state.value.documents.unshift({ id: Date.now(), name: linkName.value, reference: link.value, format: "link", digest: "demo", candidates: [] }); persist(); }
    else { await api(path.value + "/documents/link", "POST", { name: linkName.value, reference: link.value }); await load(); }
    link.value = ""; linkName.value = ""; message.value = "文档链接已保存。链接仅供查阅，自动解析请上传文件。";
  });
}
function syncBasic() {
  try {
    const config = JSON.parse(json.value);
    if (edit.value) Object.assign(config, { name: edit.value.name, key: edit.value.key, environmentId: edit.value.environmentId });
    json.value = JSON.stringify(config, null, 2);
  } catch { /* Keep invalid JSON visible for correction. */ }
}
function open(row?: Capability, doc?: Doc, candidate?: Candidate) {
  const c = row ? structuredClone(row.config) : template();
  if (row) c.revision = row.revision;
  if (doc) c.documentId = doc.id;
  if (candidate) {
    if (candidate.method === "GET") {
      c.query = endpoint("GET", candidate.path);
      c.query.query = Object.fromEntries((candidate.queryFields || []).map(k => [k, "${" + k + "}"]));
    } else if (candidate.method === "POST") {
      c.create = endpoint("POST", candidate.path);
      c.create.body = Object.fromEntries((candidate.bodyFields || []).map(k => [k, "${" + k + "}"]));
    }
    c.name = candidate.summary || "";
  }
  edit.value = c; editingId.value = row?.id || 0;
  json.value = JSON.stringify(c, null, 2); formError.value = "";
}
async function save() {
  await task(async () => {
    let config: Config;
    try { config = JSON.parse(json.value); } catch { formError.value = "JSON 格式错误"; return; }
    try {
      if (p.space === "demo") {
        if (!config.key || !config.name || !config.environmentId || !config.query) throw Error("请填写能力标识、名称、环境和查询接口");
        const id = editingId.value || Date.now(), revision = (config.revision || 0) + 1;
        const row = { id, key: config.key, revision, state: "draft", config, currentEnvironment: true };
        state.value.capabilities = [row, ...state.value.capabilities.filter(x => x.id !== id)]; persist();
      } else { await api(path.value + "/capabilities" + (editingId.value ? "/" + editingId.value : ""), editingId.value ? "PUT" : "POST", config); await load(); }
      edit.value = undefined; message.value = "草稿已保存，审核后才可用于自动准备。";
    } catch (e) { formError.value = (e as Error).message; }
  });
}
async function approve(row: Capability) {
  await task(async () => {
    if (p.space === "demo") { row.state = "approved"; persist(); }
    else { await api(path.value + "/capabilities/" + row.id + "/approve", "POST", { revision: row.revision }); await load(); }
    message.value = "能力已审核。";
  });
}
async function versions(row: Capability) {
  await task(async () => {
    historyTitle.value = row.config.name;
    history.value = p.space === "demo" ? [row] : await api(path.value + "/capabilities/" + row.id + "/versions");
  });
}
async function authSave() {
  await task(async () => {
    if (authMode.value !== "none" && !secret.value) throw Error("请填写凭据");
    if (p.space === "demo") {
      state.value.auth = state.value.auth.filter(a => a.environmentId !== authEnv.value);
      if (authMode.value !== "none") state.value.auth.push({ environmentId: authEnv.value, currentEnvironment: true });
      persist();
    } else { await api(path.value + "/auth", "PUT", { environmentId: authEnv.value, mode: authMode.value, value: secret.value }); await load(); }
    secret.value = ""; message.value = "接口凭据配置已更新。";
  });
}
async function runQuery() {
  await task(async () => {
    const params = JSON.parse(queryParams.value);
    const result = p.space === "demo" ? { count: 2, fields: ["状态"], simulated: true } :
      await api(path.value + "/capabilities/" + queryId.value + "/query", "POST", { params });
    queryResult.value = JSON.stringify(result, null, 2);
  });
}
async function runAction() {
  await task(async () => {
    if (!actionConfirm.value || !actionRecord.value) throw Error("请核对记录并确认操作");
    const params = JSON.parse(actionParams.value);
    if (p.space !== "demo") await api(path.value + "/capabilities/" + actionId.value + "/actions/" + actionKind.value,
      "POST", { recordId: actionRecord.value, params, confirm: true });
    actionId.value = 0; message.value = p.space === "demo" ? "示例操作已模拟。" : "操作完成并已回查。";
  });
}
function openAction(row: Capability) {
  actionId.value = row.id; actionKind.value = row.config.update ? "update" : "cleanup";
  actionRecord.value = ""; actionParams.value = "{}"; actionConfirm.value = false;
}
async function showActions(row: Capability) {
  await task(async () => {
    historyCapability.value = row.id;
    actionHistory.value = p.space === "demo" ? [] : await api(path.value + "/capabilities/" + row.id + "/actions");
  });
}
async function resolveAction() {
  await task(async () => {
    if (!resolutionConfirm.value || !resolutionNote.value.trim()) throw Error("请填写核实说明并确认");
    await api(path.value + "/capabilities/" + historyCapability.value + "/actions/" + resolvingAction.value + "/resolve",
      "POST", { note: resolutionNote.value, confirm: true });
    actionHistory.value = await api(path.value + "/capabilities/" + historyCapability.value + "/actions");
    resolvingAction.value = 0;
    message.value = "已记录人工核实结果。";
  });
}
async function resolveLock() {
  await task(async () => {
    if (!resolutionConfirm.value || !resolutionNote.value.trim()) throw Error("请填写核实说明并确认");
    await api(path.value + "/locks/" + resolving.value + "/resolve", "POST", { note: resolutionNote.value, confirm: true });
    resolving.value = 0; await load(); message.value = "已记录人工核实并释放操作锁。";
  });
}
onMounted(load);
</script>

<template>
  <section class="panel api-library">
    <header><div><h2>接口文档</h2><p class="muted">上传 OpenAPI、Swagger、HAR 或参考文档，或登记文档链接。单文件最大 5 MB。</p></div></header>
    <p class="muted"><a :href="'/api/' + path + '/recorder'" v-if="space !== 'demo'">下载 Playwright 请求采集脚本</a>
      在授权测试环境操作后，可将脱敏采集文件上传为 HAR 候选。</p>
    <label class="btn upload-button"><Upload :size="15" />上传文档<input type="file" accept=".json,.yaml,.yml,.har,.md,.txt,.pdf" :disabled="busy" @change="upload" /></label>
    <form class="link-form" @submit.prevent="addLink">
      <input v-model.trim="linkName" placeholder="文档名称" required maxlength="120" />
      <input v-model.trim="link" placeholder="文档地址（仅登记链接）" type="url" required />
      <button class="btn" :disabled="busy">登记链接</button>
    </form>
    <details v-for="doc in state.documents" :key="doc.id" class="doc">
      <summary>{{ doc.name }} · {{ doc.format }} · {{ doc.candidates.length }} 个候选</summary>
      <a v-if="!doc.reference && space !== 'demo'" :href="'/api/' + path + '/documents/' + doc.id + '/file'">下载已上传文档</a>
      <a v-if="doc.reference" :href="doc.reference" target="_blank" rel="noopener noreferrer">打开文档链接</a>
      <p v-if="!doc.candidates.length" class="muted">可根据文档手动配置能力。链接需要另行上传文件才能解析。</p>
      <div v-for="(c, i) in doc.candidates" :key="i" class="candidate">
        <code>{{ c.method }} {{ c.path }}</code><span>{{ c.summary }}</span>
        <button v-if="admin && ['GET','POST'].includes(c.method)" class="text-btn" @click="open(undefined, doc, c)">配置能力</button>
      </div>
    </details>
  </section>
  <section class="panel api-library">
    <header><div><h2>接口数据准备能力</h2><p class="muted">审核后的能力按产品、环境和标识匹配。修改配置后需要重新审核。</p></div>
      <button v-if="admin" class="btn primary" :disabled="busy || !p.environments.length" @click="open()"><Plus :size="16" />新增能力</button>
    </header>
    <div class="table-wrap"><table><thead><tr><th>能力</th><th>环境</th><th>版本</th><th>状态</th><th>操作</th></tr></thead>
      <tbody><tr v-for="row in state.capabilities" :key="row.id">
        <td><strong>{{ row.config.name }}</strong><br /><code>{{ row.key }}</code></td>
        <td>{{ envName(row.config.environmentId) }}</td><td>v{{ row.revision }}</td>
        <td>{{ !row.currentEnvironment ? "环境待确认" : row.state === "approved" ? "已审核" : "草稿" }}</td>
        <td class="actions">
          <button v-if="admin" class="text-btn" @click="open(row)">编辑</button>
          <button v-if="admin && row.state === 'draft'" class="text-btn" @click="approve(row)">审核启用</button>
          <button v-if="admin" class="text-btn" @click="queryId = row.id; queryResult = ''; queryParams = '{}'">查询试运行</button>
          <button v-if="admin" class="text-btn" @click="showActions(row)">操作历史</button>
          <button v-if="admin && row.state === 'approved' && (row.config.update || row.config.cleanup)" class="text-btn" @click="openAction(row)">处理记录</button>
          <button class="text-btn" @click="versions(row)">版本记录</button>
        </td>
      </tr></tbody></table></div>
    <p v-if="!state.capabilities.length" class="muted">暂无能力。先提供文档，再配置查询、创建及回查字段。</p>
    <p class="muted">用例数据方案填写 api_capability 为能力标识，api_params 为非敏感参数。已有 dataset 与能力标识完全相同时也可匹配。</p>
  </section>
  <section v-if="state.locks?.length" class="panel api-library">
    <h2>待核实的创建操作</h2>
    <p class="muted">执行中或结果不确定时会锁定同一能力。请先核对业务数据及提测单的数据预算记录。</p>
    <div v-for="lock in state.locks" :key="lock.id" class="candidate">
      <span>{{ lock.key }} · {{ envName(lock.environment) }} · 提测 #{{ lock.ticket }}</span>
      <button v-if="admin" class="text-btn" @click="resolving = lock.id; resolutionNote = ''; resolutionConfirm = false">人工核实并释放</button>
    </div>
  </section>
  <section v-if="admin" class="panel api-library">
    <h2>测试环境接口凭据</h2>
    <p class="muted">凭据加密保存，绑定当前环境入口。接口使用该环境的主机，仅支持 Bearer 或 Basic。</p>
    <form class="link-form" @submit.prevent="authSave">
      <select v-model.number="authEnv" required><option v-for="e in p.environments" :key="e.id" :value="e.id">{{ e.name }}</option></select>
      <select v-model="authMode"><option value="bearer">Bearer Token</option><option value="basic">Basic 用户名:密码</option><option value="none">清除凭据</option></select>
      <input v-if="authMode !== 'none'" v-model="secret" type="password" autocomplete="new-password" placeholder="输入接口凭据" />
      <button class="btn" :disabled="busy">保存凭据</button>
    </form>
    <small v-for="a in state.auth" :key="a.environmentId">{{ envName(a.environmentId) }} · {{ a.currentEnvironment ? "已配置" : "需重新配置" }}　</small>
  </section>
  <p v-if="error" class="error" role="alert">{{ error }}</p><p v-if="message" class="muted" role="status">{{ message }}</p>
  <Modal v-if="edit" title="配置接口能力" @close="edit = undefined">
    <form @submit.prevent="save">
      <div class="modal-body form-body">
        <div class="link-form">
          <label>能力名称<input v-model="edit.name" @change="syncBasic" /></label>
          <label>能力标识<input v-model="edit.key" @change="syncBasic" /></label>
          <label>测试环境<select v-model.number="edit.environmentId" @change="syncBasic"><option v-for="e in p.environments" :key="e.id" :value="e.id">{{ e.name }}</option></select></label>
        </div>
        <p class="muted">下方配置包含接口路径、字段映射和参数。query 必须为 GET，create 每次只创建一条。响应路径使用 JSON Pointer。参数写为 ${参数名}，运行时提供 run_id、case_id、data_key、index、marker。查询须配置 totalPointer 或确认 queryComplete。可填写 scriptPath 使用执行机审核目录中的 Python 脚本。</p>
        <textarea v-model="json" class="config-editor" spellcheck="false" required />
        <p v-if="formError" class="error">{{ formError }}</p>
      </div>
      <footer class="modal-foot"><button class="btn" type="button" @click="edit = undefined">取消</button><button class="btn primary" :disabled="busy">保存草稿</button></footer>
    </form>
  </Modal>
  <Modal v-if="history" :title="'版本记录 · ' + historyTitle" @close="history = undefined">
    <div class="modal-body"><pre class="config-preview">{{ JSON.stringify(history, null, 2) }}</pre></div>
  </Modal>
  <Modal v-if="actionHistory && !resolvingAction" title="接口操作历史" @close="actionHistory = undefined">
    <div class="modal-body">
      <p v-if="!actionHistory.length" class="muted">暂无操作记录。</p>
      <div v-for="a in actionHistory" :key="a.id" class="candidate">
        <span>#{{ a.id }} · {{ a.action }} · {{ a.record_id }} · {{ a.state }} {{ a.resolution }}</span>
        <button v-if="a.state === 'unknown'" class="text-btn" @click="resolvingAction = a.id; resolutionNote = ''; resolutionConfirm = false">核实结果</button>
      </div>
    </div>
  </Modal>
  <Modal v-if="resolvingAction" title="核实操作结果" @close="resolvingAction = 0">
    <form @submit.prevent="resolveAction"><div class="modal-body form-body">
      <label class="field">业务回查说明<textarea v-model.trim="resolutionNote" required /></label>
      <label><input type="checkbox" v-model="resolutionConfirm" required /> 已核对业务记录</label>
      <p v-if="error" class="error">{{ error }}</p>
    </div><footer class="modal-foot"><button class="btn" type="button" @click="resolvingAction = 0">取消</button><button class="btn primary" :disabled="busy">确认核实</button></footer></form>
  </Modal>
  <Modal v-if="resolving" title="核实创建结果" @close="resolving = 0">
    <form @submit.prevent="resolveLock"><div class="modal-body form-body">
      <label class="field">实际创建和回查情况<textarea v-model.trim="resolutionNote" required /></label>
      <label><input type="checkbox" v-model="resolutionConfirm" required /> 已停止相关执行并核对业务记录与预算</label>
      <p v-if="error" class="error">{{ error }}</p>
    </div><footer class="modal-foot"><button class="btn" type="button" @click="resolving = 0">取消</button><button class="btn primary" :disabled="busy">确认释放</button></footer></form>
  </Modal>
  <Modal v-if="actionId" title="处理测试记录" @close="actionId = 0">
    <form @submit.prevent="runAction"><div class="modal-body form-body">
      <label class="field">操作<select v-model="actionKind"><option value="update">更新</option><option value="cleanup">清理</option></select></label>
      <label class="field">记录编号<input v-model.trim="actionRecord" required /></label>
      <label class="field">查询及操作参数 JSON<textarea v-model="actionParams" required /></label>
      <label><input type="checkbox" v-model="actionConfirm" required /> 我已核对该条自动化测试记录，确认执行</label>
      <p v-if="error" class="error">{{ error }}</p>
    </div><footer class="modal-foot"><button class="btn" type="button" @click="actionId = 0">取消</button><button class="btn primary" :disabled="busy">确认执行</button></footer></form>
  </Modal>
  <Modal v-if="queryId" title="只读查询试运行" @close="queryId = 0">
    <form @submit.prevent="runQuery"><div class="modal-body form-body">
      <p class="muted">使用配置的环境凭据发起 GET 查询，仅显示匹配数量与字段名。</p>
      <label class="field">参数 JSON<textarea v-model="queryParams" required /></label>
      <pre v-if="queryResult">{{ queryResult }}</pre><p v-if="error" class="error">{{ error }}</p>
    </div><footer class="modal-foot"><button class="btn" type="button" @click="queryId = 0">关闭</button><button class="btn primary" :disabled="busy">执行查询</button></footer></form>
  </Modal>
</template>

<style scoped>
.api-library { padding: 20px 24px; margin-top: 16px; }
header,.link-form,.candidate,.actions { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
header { justify-content:space-between; } h2 { font-size:18px; margin:0; }
.link-form { margin:12px 0; } .link-form input { flex:1; min-width:160px; }
.upload-button { display:inline-flex; align-items:center; gap:6px; cursor:pointer; margin-top:10px; }
.upload-button input { display:none; } .doc { padding:10px 0; border-bottom:1px solid var(--line); }
summary { cursor:pointer; } .candidate { padding:8px 0; overflow-wrap:anywhere; }
.table-wrap,.config-preview { overflow:auto; } table { width:100%; border-collapse:collapse; margin-top:12px; }
th,td { padding:10px; text-align:left; border-bottom:1px solid var(--line); }
.config-editor { min-height:420px; font-family:monospace; width:100%; } .config-preview { max-height:55vh; white-space:pre-wrap; }
</style>
