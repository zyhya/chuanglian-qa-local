<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { Database as DatabaseIcon, Plus, Pencil } from "lucide-vue-next";
import Modal from "./Modal.vue";
import type { Entry } from "./catalog";
import { engineNames, type Database, type DatabaseInput } from "./materials";
const props = defineProps<{
  project: Entry;
  demo: boolean;
  action: (
    projectId: number,
    data: DatabaseInput,
    id?: number,
    test?: boolean,
  ) => Promise<void>;
}>();
const emit = defineEmits<{ close: [] }>();
const empty = (): DatabaseInput => ({
  name: "",
  engine: "mysql",
  host: "",
  port: 3306,
  database: "",
  username: "",
  authSource: "admin",
  tls: true,
  enabled: true,
});
const data = ref<DatabaseInput>(empty()),
  editing = ref(false),
  original = ref<Database>(),
  busy = ref(false),
  error = ref(""),
  status = ref("");
const password = ref(""),
  clearPassword = ref(false);
const rows = computed(() => props.project.databases || []);
const accountNotice = "只能填写只读权限的数据库账号。";
function start(row?: Database) {
  original.value = row;
  data.value = row
    ? {
        name: row.name,
        engine: row.engine,
        host: row.host,
        port: row.port,
        database: row.database,
        username: row.username,
        authSource: row.authSource,
        tls: row.tls,
        enabled: row.enabled,
      }
    : empty();
  password.value = "";
  clearPassword.value = false;
  editing.value = true;
  error.value = status.value = "";
}
function engineChange() {
  data.value.port = data.value.engine === "mysql" ? 3306 : 27017;
}
watch(
  [data, password],
  () => {
    status.value = "";
    error.value = "";
  },
  { deep: true, flush: "sync" },
);
async function save(test = false) {
  if (busy.value) return;
  busy.value = true;
  status.value = error.value = "";
  try {
    const v = { ...data.value };
    v.name = v.name.trim();
    v.host = v.host.trim();
    v.database = v.database.trim();
    v.username = v.username.trim();
    if (
      !v.name ||
      !v.host ||
      !v.database ||
      !v.port ||
      (!v.username && v.engine === "mysql")
    )
      throw new Error("请补全连接名称、主机、端口、数据库和所需用户名");
    if (
      !props.demo &&
      (clearPassword.value || password.value || !original.value?.hasPassword)
    )
      v.password = clearPassword.value ? "" : password.value;
    await props.action(props.project.id, v, original.value?.id, test);
    if (test) status.value = "连接成功";
    else {
      editing.value = false;
      password.value = "";
      status.value = "连接已保存";
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function back() {
  editing.value = false;
  error.value = status.value = password.value = "";
}
</script>
<template>
  <Modal
    :title="'数据库配置 · ' + project.name"
    wide
    @close="!busy && emit('close')"
  >
    <div v-if="!editing" class="modal-body form-body">
      <div class="database-toolbar">
        <strong>项目数据库</strong
        ><button class="btn primary small" @click="start()">
          <Plus :size="15" />新增连接
        </button>
      </div>
      <p class="notice database-notice" role="note">
        <strong>注意事项</strong><span>{{ accountNotice }}</span>
      </p>
      <p v-if="!rows.length" class="field-help">
        添加业务数据库后，本项目的新提测单可按业务记录进行只读核对。
      </p>
      <div v-for="r in rows" :key="r.id" class="database-item">
        <DatabaseIcon :size="19" />
        <div>
          <strong>{{ r.name }}</strong
          ><small
            >{{ engineNames[r.engine] }} · {{ r.host }}:{{ r.port }} /
            {{ r.database }}</small
          >
        </div>
        <span class="admin-status" :class="{ enabled: r.enabled }">{{
          r.enabled ? "已启用" : "已停用"
        }}</span
        ><button
          class="text-btn"
          :aria-label="'编辑连接 ' + r.name"
          @click="start(r)"
        >
          <Pencil :size="14" />编辑
        </button>
      </div>
      <p v-if="status" role="status" class="field-help">{{ status }}</p>
    </div>
    <form v-else @submit.prevent="save(false)">
      <div class="modal-body form-body">
        <div class="form-grid">
          <label class="field"
            >连接名称<b> *</b
            ><input
              v-model="data.name"
              required
              maxlength="64"
              placeholder="例如 业务主库"
          /></label>
          <label class="field"
            >数据库类型<select v-model="data.engine" @change="engineChange">
              <option value="mysql">MySQL</option>
              <option value="mongo">MongoDB</option>
            </select></label
          >
        </div>
        <div class="form-grid">
          <label class="field"
            >主机地址<b> *</b
            ><input
              v-model.trim="data.host"
              required
              maxlength="253"
              placeholder="主机名或 IP"
          /></label>
          <label class="field"
            >端口<b> *</b
            ><input
              v-model.number="data.port"
              required
              type="number"
              min="1"
              max="65535"
          /></label>
        </div>
        <div class="form-grid">
          <label class="field"
            >数据库名<b> *</b
            ><input
              v-model.trim="data.database"
              maxlength="64"
              required
              placeholder="待核对的业务库"
          /></label>
          <label v-if="data.engine === 'mongo'" class="field"
            >认证库<input
              v-model.trim="data.authSource"
              required
              maxlength="64"
              placeholder="admin"
          /></label>
        </div>
        <p id="database-account-notice" class="notice database-notice" role="note">
          <strong>注意事项</strong><span>{{ accountNotice }}</span>
        </p>
        <div class="form-grid">
          <label class="field"
            >用户名<b v-if="data.engine === 'mysql'"> *</b
            ><input
              v-model.trim="data.username"
              aria-describedby="database-account-notice"
              :required="data.engine === 'mysql'"
              maxlength="128"
              autocomplete="off"
              placeholder="只读账号"
          /></label>
          <label class="field"
            >数据库密码<input
              v-model="password"
              :disabled="demo || clearPassword"
              type="password"
              autocomplete="new-password"
              maxlength="2048"
              :placeholder="
                demo
                  ? '示例模式不保存密码'
                  : original?.hasPassword
                    ? '留空保留已保存密码'
                    : '填写数据库密码'
              "
          /></label>
        </div>
        <label v-if="!demo && original?.hasPassword" class="field-help"
          ><input type="checkbox" v-model="clearPassword" />
          清除已保存密码</label
        >
        <div class="form-grid">
          <label class="field"
            >传输加密<select v-model="data.tls">
              <option :value="true">TLS 并校验证书</option>
              <option :value="false">不使用 TLS</option>
            </select></label
          >
          <label class="field"
            >状态<select v-model="data.enabled">
              <option :value="true">启用</option>
              <option :value="false">停用</option>
            </select></label
          >
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <p v-if="status" class="field-help" role="status">{{ status }}</p>
        <small v-if="demo" class="field-help"
          >示例仅保存连接说明。团队工作区可验证实际连通性。</small
        >
      </div>
      <footer class="modal-foot">
        <button
          v-if="!demo"
          type="button"
          class="btn db-probe"
          :disabled="busy"
          @click="save(true)"
        >
          测试连接</button
        ><button type="button" class="btn" :disabled="busy" @click="back">
          返回</button
        ><button class="btn primary" :disabled="busy">
          {{ busy ? "处理中…" : "保存连接" }}
        </button>
      </footer>
    </form>
  </Modal>
</template>

<style scoped>
.database-notice { margin: 0; }
.database-notice strong { flex-shrink: 0; }
</style>
