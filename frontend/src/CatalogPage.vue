<script setup lang="ts">
import { computed, ref } from "vue";
import { Bot, ChevronRight, Cpu, Download, Folder, Package, Pencil, Plus, Search, Trash2, Upload } from "lucide-vue-next";
import SkillUpload from "./SkillUpload.vue";
import EntryEditor from "./EntryEditor.vue";
import DatabasePanel from "./DatabasePanel.vue";
import Modal from "./Modal.vue";
import builtinArchive from "../../backend/assets/a-e2e-test-workflow.zip?url";
import playwrightArchive from "../../backend/assets/a-e2e-test-workflow-playwright.zip?url";
import DemoSkillDownload from "./DemoSkillDownload.vue";
import type { DatabaseInput } from "./materials";
import {
  names,
  terminalNames,
  efforts,
  engineNames, runtimeNames, agentSkill, skillLabel, type AgentType, type WorkflowSkill,
  type Kind,
  type Entry,
  type Catalog,
  type EntryInput,
  type EnvironmentLoginEdit,
} from "./catalog";
import type { Ticket } from "./tickets";
const props = defineProps<{
  kind: Kind;
  catalog: Catalog;
  parent?: Entry;
  childHref?: (entry: Entry) => string;
  versionsHref: (entry: Entry) => string;
  modelOptions: string[];
  localServices: AgentType[] | null;
  agentOptions: AgentType[] | null;
  tickets: Ticket[];
  projectCounts?: Record<number, number>;
  demo: boolean;
  uploadSkill: (file: File, skillId?: number) => Promise<WorkflowSkill>;
  setDefault: (id: number) => Promise<void>;
  databaseAction: (
    projectId: number,
    data: DatabaseInput,
    id?: number,
    test?: boolean,
  ) => Promise<void>;
  save: (kind: Kind, data: EntryInput, id?: number, logins?: EnvironmentLoginEdit) => Promise<Entry>;
  deleteProject: (id: number) => Promise<void>;
  verifyModel: (id: number) => Promise<void>;
  deleteModel: (id: number) => Promise<void>;
}>();
const emit = defineEmits<{ saved: [string]; refreshed: [] }>();
const query = ref(""),
  show = ref(false),
  editing = ref<Entry>();
const deleteTarget = ref<Entry>(),
  deleting = ref(false),
  deleteError = ref("");
const icon = { projects: Folder, products: Folder, environments: Folder, agents: Bot, models: Cpu };
const columnLabels = { projects: "关联提测", products: "产品说明", environments: "测试端 / 环境", models: "模型服务", agents: "执行模型" };
const dbProjectId = ref<number>();
const uploadingSkill = ref(false), changingDefault = ref(false), defaultError = ref("");
const editingSkill = ref<WorkflowSkill>();
async function makeDefault(row: Entry) {
  if (changingDefault.value) return;
  changingDefault.value = true;
  defaultError.value = "";
  try { await props.setDefault(row.id); emit("saved", "默认执行器已设为「" + row.name + "」"); }
  catch (e) { defaultError.value = (e as Error).message; }
  finally { changingDefault.value = false; }
}
function skillAdded(skill: WorkflowSkill) {
  const updated = !!editingSkill.value;
  closeSkillUpload();
  emit("saved", "Skill「" + skill.name + "」" + (updated ? "已更新" : "已保存"));
}
function closeSkillUpload() {
  uploadingSkill.value = false;
  editingSkill.value = undefined;
}
const dbProject = computed(() =>
  props.catalog.projects.find((p) => p.id === dbProjectId.value),
);
const rows = computed(() => {
  const search = query.value.trim().toLowerCase();
  return props.catalog[props.kind].filter((row) => {
    if (props.kind === "products" && row.projectId !== props.parent?.id) return false;
    if (props.kind === "environments" && row.productId !== props.parent?.id) return false;
    return row.name.toLowerCase().includes(search);
  });
});
function openChild(row: Entry) {
  if (props.childHref) location.hash = props.childHref(row);
}
function open(entry?: Entry) {
  editing.value = entry;
  show.value = true;
}
function done(row: Entry) {
  show.value = false;
  emit("saved", names[props.kind] + "「" + row.name + "」已保存");
}
function countTickets(id: number) {
  if (props.projectCounts) return props.projectCounts[id] ?? 0;
  return props.tickets.filter((t) => t.projectId === id).length;
}
const verifying = ref(new Set<number>());
function references(id: number) {
  return props.catalog.agents.filter(a => a.modelId === id)
    .map(a => a.name + (a.enabled ? "（已启用）" : "（已停用）")).join("、");
}
async function verify(id: number) {
  verifying.value.add(id);
  defaultError.value = "";
  try { await props.verifyModel(id); }
  catch (e) { defaultError.value = (e as Error).message; }
  finally { verifying.value.delete(id); }
}
function openDelete(row: Entry) {
  deleteError.value = "";
  deleteTarget.value = row;
}
async function confirmDelete() {
  const target = deleteTarget.value;
  if (!target || deleting.value) return;
  deleting.value = true;
  deleteError.value = "";
  try {
    if (props.kind === "models") await props.deleteModel(target.id);
    else await props.deleteProject(target.id);
    deleteTarget.value = undefined;
    emit("saved", names[props.kind] + "「" + target.name + "」已删除");
  } catch (e) {
    deleteError.value = (e as Error).message;
  } finally {
    deleting.value = false;
  }
}
</script>
<template>
  <section class="panel admin-panel">
    <div class="panel-heading">
      <div class="panel-title">
        <span class="panel-icon"
          ><component :is="icon[kind]" :size="18"
        /></span>
        <h2>{{ kind === 'agents' ? '执行器' : names[kind] }}列表</h2>
      </div>
      <div class="catalog-actions">
      <button class="btn primary" @click="open()">
        <Plus :size="16" />新建{{ kind === 'agents' ? '执行器' : names[kind] }}
      </button>
      </div>
    </div>
    <div class="admin-search">
      <label class="search"
        ><Search :size="16" /><input
          v-model="query"
          :aria-label="'搜索' + names[kind]"
          :placeholder="'搜索' + names[kind] + '名称'" /></label
      ><span class="count-info">{{ rows.length }} 项</span>
    </div>
    <p v-if="defaultError" class="error" role="alert">{{ defaultError }}</p>
    <div v-if="rows.length" class="admin-table-wrap">
      <table class="admin-table responsive-admin">
        <thead>
          <tr>
            <th>{{ kind === "agents" ? "执行器" : names[kind] }}名称</th>
            <th v-if="kind === 'agents'">Agent</th>
            <th>{{ columnLabels[kind] }}</th>
            <th v-if="kind === 'agents'">工作流 Skill</th>
            <th v-if="kind === 'models'">最近验证</th><th v-if="kind === 'models'">引用的执行器</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.id" :class="{ 'catalog-nav-row': childHref }" @click="openChild(row)">
            <td>
              <a v-if="childHref" class="catalog-name-link" :href="childHref(row)" @click.stop>{{ row.name }}</a>
              <strong v-else>{{ row.name }}</strong>
              <small v-if="kind === 'models'">{{
                row.code || (row.engine === "zcode" ? "跟随 ZCode 本机模型" : "跟随 Codex CLI 默认模型")
              }}</small>
              <small v-else-if="kind === 'projects' && row.description">{{
                row.description
              }}</small>
              <small v-else-if="kind === 'environments'">{{row.entry}}</small>
              <small v-if="kind === 'agents' && row.isDefault" class="default-mark">默认执行器</small>
            </td>
            <td v-if="kind === 'agents'" data-label="Agent">{{ runtimeNames[row.agentType || "codex"] }}</td>
            <td :data-label="columnLabels[kind]">
              {{
                kind === "products" ? row.description || "—" : kind === "environments" ? [terminalNames[row.terminal || ""] || row.terminal, row.environment].join(" / ") : kind === "projects"
                  ? countTickets(row.id) + " 单"
                  : kind === "models"
                    ? engineNames[row.engine || "codex"]
                    : catalog.models.find((m) => m.id === row.modelId)?.name || "模型已删除"
              }}
              <small v-if="kind === 'models' && (row.engine || 'codex') === 'codex'">推理强度 · {{ efforts[row.effort || ""] }}</small>
            </td>
            <td v-if="kind === 'agents'" data-label="工作流 Skill">
              {{ agentSkill(catalog,row)?.name }}<small>{{ skillLabel(agentSkill(catalog,row)).split(" · ").slice(1).join(" · ") }}</small>
            </td>
            <td v-if="kind === 'models'" data-label="最近验证">{{ row.verification || "尚未验证" }}<small v-if="row.verifiedAt">{{ new Date(row.verifiedAt).toLocaleString("zh-CN", {hour12:false}) }}</small></td>
            <td v-if="kind === 'models'" data-label="引用的执行器">{{ references(row.id) || "无" }}</td>
            <td data-label="状态">
              <span class="admin-status" :class="{ enabled: row.enabled }">{{
                row.enabled ? "已启用" : "已停用"
              }}</span>
              <small v-if="kind === 'environments' && !demo">{{row.testLoginCount || 0}} 个测试账号</small>
            </td>
            <td class="admin-actions-cell">
              <button v-if="kind === 'models'" class="text-btn" :disabled="verifying.has(row.id)" :aria-label="'验证 ' + row.name"
                @click.stop="verify(row.id)">{{ verifying.has(row.id) ? '验证中…' : '验证' }}</button>
              <a v-if="kind === 'products'" class="text-btn" :href="'#'+(demo?'demo':'team')+'/projects/'+row.projectId+'/products/'+row.id+'/library'" :aria-label="'用例库 ' + row.name" @click.stop>用例库</a>
              <a v-if="kind === 'products'" class="text-btn" :href="'#'+(demo?'demo':'team')+'/projects/'+row.projectId+'/products/'+row.id+'/datasets'" @click.stop>测试数据</a>
              <a v-if="kind === 'products'" class="text-btn" :href="versionsHref(row)" :aria-label="'版本管理 ' + row.name" @click.stop>
                版本管理
              </a>
              <a v-if="kind === 'products' && childHref" class="text-btn" :href="childHref(row)" :aria-label="'配置环境 ' + row.name" @click.stop>
                配置环境<ChevronRight :size="14" aria-hidden="true" />
              </a>
              <button
                v-if="kind === 'projects'"
                class="text-btn db-link"
                :aria-label="'数据库配置 ' + row.name"
                @click.stop="dbProjectId = row.id"
              >
                数据库配置<span v-if="row.databases?.length"
                  >（{{ row.databases.length }}）</span
                >
              </button>
              <button
                class="text-btn"
                :aria-label="'编辑' + row.name"
                @click.stop="open(row)"
              >
                <Pencil :size="14" />编辑
              </button>
              <button v-if="kind === 'agents' && row.enabled && !row.isDefault" class="text-btn"
                :disabled="changingDefault" @click.stop="makeDefault(row)">设为默认</button>
              <button
                v-if="kind === 'projects' || kind === 'models'"
                class="text-btn danger"
                :aria-label="'删除' + names[kind] + ' ' + row.name"
                @click.stop="openDelete(row)"
              >
                <Trash2 :size="14" />删除
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="empty">
      <span><component :is="icon[kind]" :size="25" /></span>
      <h3>{{ query ? "没有匹配的" + names[kind] : "暂无" + names[kind] }}</h3>
      <p v-if="!query">
        {{
          kind === "projects"
            ? "新建项目后，研发就可以在提测单中选择。"
            : "可通过右上角按钮新建配置。"
        }}
      </p>
    </div>
    <EntryEditor
      v-if="show"
      :kind="kind"
      :catalog="catalog"
      :parent="parent"
      :entry="editing"
      :model-options="modelOptions"
      :local-services="localServices"
      :agent-options="agentOptions"
      :team="!demo"
      :upload-skill="uploadSkill"
      :save="save"
      @close="show = false"
      @saved="done" @refreshed="emit('refreshed')"
    />
    <DatabasePanel
      v-if="dbProject"
      :project="dbProject"
      :demo="demo"
      :action="databaseAction"
      @close="dbProjectId = undefined"
    />
    <Modal v-if="deleteTarget" :title="'删除' + names[kind]" @close="!deleting && (deleteTarget = undefined)">
      <div class="modal-body">
        <p>确定删除{{ names[kind] }}「{{ deleteTarget.name }}」吗？删除后无法恢复。</p>
        <p v-if="kind === 'models' && references(deleteTarget.id)">引用的执行器：{{ references(deleteTarget.id) }}</p>
        <p v-if="kind === 'models' && deleteTarget.hasApiKey">该模型保存的 API Key 也将删除。</p>
        <p v-if="deleteError" class="error" role="alert">{{ deleteError }}</p>
      </div>
      <footer class="modal-foot">
        <button class="btn" :disabled="deleting" @click="deleteTarget = undefined">取消</button>
        <button class="btn danger" :disabled="deleting" @click="confirmDelete">
          {{ deleting ? "删除中…" : "确认删除" }}
        </button>
      </footer>
    </Modal>
  </section>
  <section v-if="kind === 'agents'" class="panel admin-panel skill-list" aria-labelledby="skill-list-title">
    <div class="panel-heading">
      <div class="panel-title">
        <span class="panel-icon"><Package :size="18" /></span>
        <h2 id="skill-list-title">Skill 列表</h2>
      </div>
      <button type="button" class="btn" @click="uploadingSkill = true">
        <Upload :size="16" />上传 Skill
      </button>
    </div>
    <p v-if="demo" class="muted">上传的示例 Skill 保存在当前浏览器，可用于模拟执行。</p>
    <table v-if="catalog.skills.length" class="admin-table responsive-admin" aria-labelledby="skill-list-title">
      <thead><tr>
        <th scope="col">Skill 名称</th><th scope="col">版本</th><th scope="col">操作</th>
      </tr></thead>
      <tbody>
        <tr v-for="skill in catalog.skills" :key="skill.id">
          <td><strong>{{ skill.name }}</strong><small v-if="skill.builtin">平台内置</small></td>
          <td>{{ skill.version || (demo && !skill.digest ? '示例版本' : '未标注版本') }}</td>
          <td class="admin-actions-cell">
            <button class="text-btn" type="button" :aria-label="'更新 ' + skill.name" @click="editingSkill = skill">
              <Pencil :size="14" />更新
            </button>
            <DemoSkillDownload v-if="demo && skill.digest && !skill.packaged" :skill="skill" />
            <a v-else class="text-btn" :href="demo ? (skill.pageDriver === 'playwright' ? playwrightArchive : builtinArchive) : `/api/skills/${skill.id}/download`" :download="skill.name + '.zip'"
               :aria-label="'下载 ' + skill.name"><Download :size="15" />下载 ZIP</a>
          </td>
        </tr>
      </tbody>
    </table>
    <p v-else class="empty">尚未上传 Skill</p>
    <SkillUpload v-if="uploadingSkill || editingSkill" :upload="uploadSkill" :skill="editingSkill"
      @close="closeSkillUpload" @uploaded="skillAdded" />
  </section>
</template>

<style scoped>
.skill-list { margin-top: 20px; overflow: hidden; }
.skill-list table { white-space: normal; table-layout: fixed; }
.skill-list th, .skill-list td { overflow-wrap: anywhere; }
.skill-list th:first-child { width: 48%; }
.skill-list th:last-child, .skill-list td:last-child { text-align: right; }
.skill-list .text-btn { white-space: nowrap; margin-left: 8px; }
.skill-list tbody tr { cursor: default; }
@media (max-width: 600px) {
  .skill-list th:first-child { width: 41%; }
}
</style>
