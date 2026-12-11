<script setup lang="ts">
import { onMounted, ref } from "vue";
import { Plus } from "lucide-vue-next";
import Modal from "./Modal.vue";
import { api } from "./api";
import type { Space, Submitter } from "./tickets";
import type { RoleCatalog } from "./access";

const props = defineProps<{ space: Space }>();
const accounts = ref<Submitter[]>([]);
const roles = ref<RoleCatalog["roles"]>([]);
const roleId = ref<number>();
const assigning = ref<Submitter>();
const editing = ref(false);
const busy = ref(false);
const error = ref("");
const formError = ref("");
const username = ref("");
const name = ref("");
const password = ref("");
const resetting = ref<Submitter>();
const newPassword = ref("");
const confirmPassword = ref("");
const notice = ref("");
const loading = ref(props.space !== "demo");

onMounted(async () => {
  if (props.space === "demo") return;
  try {
    const [accountsList, catalog] = await Promise.all([api("submitters"), api("roles")]);
    accounts.value = accountsList;
    roles.value = (catalog as RoleCatalog).roles.filter(role => role.manageable);
  } catch (e) { error.value = (e as Error).message; }
  finally { loading.value = false; }
});
function start() {
  username.value = name.value = password.value = formError.value = "";
  assigning.value = undefined;
  roleId.value = roles.value[0]?.id;
  editing.value = true;
}
function chooseRole(account: Submitter) {
  assigning.value = account;
  roleId.value = account.roleId;
  formError.value = "";
  editing.value = true;
}
async function save() {
  if (!roleId.value) return;
  busy.value = true;
  formError.value = "";
  try {
    if (assigning.value) {
      const updated = await api("submitters/" + assigning.value.id + "/role", "PUT", { roleId: roleId.value });
      Object.assign(assigning.value, updated);
    } else {
      const account: Submitter = await api("submitters", "POST", {
        username: username.value, displayName: name.value, password: password.value, roleId: roleId.value,
      });
      accounts.value.unshift(account);
    }
    password.value = "";
    editing.value = false;
  } catch (e) { formError.value = (e as Error).message; }
  finally { busy.value = false; }
}
function closeReset() {
  newPassword.value = confirmPassword.value = formError.value = "";
  resetting.value = undefined;
}
function openReset(account: Submitter) {
  closeReset();
  notice.value = "";
  resetting.value = account;
}
async function applyReset() {
  const account = resetting.value;
  if (!account || busy.value) return;
  if (newPassword.value !== confirmPassword.value) {
    formError.value = "两次输入的密码不一致";
    return;
  }
  busy.value = true;
  formError.value = "";
  try {
    await api("submitters/" + account.id + "/password", "PUT", { password: newPassword.value });
    closeReset();
    notice.value = account.username + " 的密码已重置，请使用新密码登录。";
  } catch (e) { formError.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function setState(account: Submitter) {
  busy.value = true;
  error.value = "";
  try {
    const result = await api("submitters/" + account.id + "/state", "PUT", { enabled: !account.enabled });
    account.enabled = result.enabled;
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
</script>

<template>
  <section aria-labelledby="accounts-title">
    <header class="page-head">
      <h1 id="accounts-title">账号管理</h1>
      <button v-if="space !== 'demo'" class="btn primary" type="button" @click="start" :disabled="loading">
        <Plus :size="16" aria-hidden="true" />新增账号
      </button>
    </header>
    <div class="panel accounts-panel">
      <p v-if="space === 'demo'" class="accounts-message muted">切换到团队工作区后可维护账号。</p>
      <template v-else>
        <p v-if="error" class="accounts-message error" role="alert">{{ error }}</p>
        <p v-if="notice" class="accounts-message muted" role="status">{{ notice }}</p>
        <p v-if="loading" class="accounts-message muted" role="status">正在读取账号…</p>
        <p v-else-if="!accounts.length && !error" class="accounts-message muted">暂无账号。</p>
        <table v-if="accounts.length" class="admin-table accounts-table" aria-label="账号列表">
          <colgroup>
            <col class="account-column" /><col /><col /><col class="status-column" /><col class="actions-column" />
          </colgroup>
          <thead>
            <tr>
              <th scope="col">账号</th><th scope="col">姓名</th><th scope="col">角色</th><th scope="col">状态</th>
              <th scope="col" class="actions-cell">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="account in accounts" :key="account.id">
              <td class="account-cell"><strong>{{ account.username }}</strong></td>
              <td class="name-cell"><span class="account-field-label" aria-hidden="true">姓名</span>{{ account.displayName }}</td>
              <td class="role-cell"><span class="account-field-label" aria-hidden="true">角色</span>{{ account.roleName }}</td>
              <td class="status-cell">
                <span class="admin-status" :class="{ enabled: account.enabled }">{{ account.enabled ? '已启用' : '已停用' }}</span>
              </td>
              <td class="actions-cell" :class="{ 'empty-actions': !account.manageable }">
                <div v-if="account.manageable" class="account-actions">
                  <button type="button" class="text-btn" :aria-label="'绑定角色 · ' + account.username" :disabled="busy" @click="chooseRole(account)">绑定角色</button>
                  <button type="button" class="text-btn" :aria-label="'重置密码 · ' + account.username" :disabled="busy" @click="openReset(account)">重置密码</button>
                  <button type="button" class="text-btn" :class="{ danger: account.enabled }" :disabled="busy" @click="setState(account)">{{ account.enabled ? '停用' : '启用' }}</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </template>
    </div>
    <Modal v-if="editing" :title="assigning ? '绑定角色 · ' + assigning.username : '新增账号'" @close="!busy && (editing = false)">
      <form @submit.prevent="save">
        <div class="modal-body">
          <template v-if="!assigning">
          <label class="field">账号<input v-model.trim="username" maxlength="64" autocomplete="off" required /></label>
          <label class="field">姓名<input v-model.trim="name" maxlength="64" required /></label>
          <label class="field">初始密码<input v-model="password" type="password" minlength="8" maxlength="256" autocomplete="new-password" required /></label>
          </template>
          <label class="field">角色
            <select v-model="roleId" required>
              <option :value="undefined" disabled>请选择角色</option>
              <option v-for="role in roles" :key="role.id" :value="role.id">{{ role.name }}</option>
            </select>
          </label>
          <p v-if="formError" class="error" role="alert">{{ formError }}</p>
        </div>
        <div class="modal-foot"><button type="button" class="btn" :disabled="busy" @click="editing = false">取消</button><button class="btn primary" :disabled="busy || !roleId">{{ assigning ? '保存绑定' : '创建账号' }}</button></div>
      </form>
    </Modal>
    <Modal v-if="resetting" :title="'重置密码 · ' + resetting.username" @close="!busy && closeReset()">
      <form @submit.prevent="applyReset">
        <div class="modal-body">
          <p class="muted">新密码至少 8 位。保存后，该账号的现有登录会话会退出。</p>
          <label class="field">新密码
            <input v-model="newPassword" type="password" minlength="8" maxlength="256" autocomplete="new-password" required />
          </label>
          <label class="field">确认新密码
            <input v-model="confirmPassword" type="password" minlength="8" maxlength="256" autocomplete="new-password" required />
          </label>
          <p v-if="formError" class="error" role="alert">{{ formError }}</p>
        </div>
        <div class="modal-foot">
          <button type="button" class="btn" :disabled="busy" @click="closeReset">取消</button>
          <button class="btn primary" :disabled="busy">确认重置</button>
        </div>
      </form>
    </Modal>
  </section>
</template>

<style scoped>
.accounts-panel { container-type: inline-size; overflow: hidden; }
.accounts-message { margin: 0; padding: 16px 20px; }
.accounts-table { table-layout: fixed; white-space: normal; }
.accounts-table th { font-size: 13px; border-top: 0; padding-block: 10px; }
.accounts-table td { padding-block: 10px; overflow-wrap: anywhere; vertical-align: middle; }
.accounts-table td:first-child { width: auto; }
.accounts-table tbody tr { cursor: default; }
.account-column { width: 25%; }
.status-column { width: 110px; }
.actions-column { width: 220px; }
.accounts-table .actions-cell { text-align: right; }
.account-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 12px; }
.account-actions .text-btn { min-height: 32px; padding: 4px 3px; white-space: nowrap; }
.account-actions .text-btn:last-child { padding-inline-end: 0; }
.account-field-label { display: none; }

@container (max-width: 640px) {
  .accounts-table, .accounts-table tbody { display: block; width: 100%; }
  .accounts-table colgroup { display: none; }
  .accounts-table thead { position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }
  .accounts-table tbody tr {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-areas: "account status" "name name" "role role" "actions actions";
    align-items: center;
    gap: 8px 14px;
    border-bottom: 1px solid var(--line);
    padding: 14px 16px;
  }
  .accounts-table tbody tr:last-child { border-bottom: 0; }
  .accounts-table tbody tr > td { display: block; padding: 0; border: 0; min-width: 0; }
  .accounts-table .account-cell { grid-area: account; }
  .accounts-table .name-cell { grid-area: name; }
  .accounts-table .role-cell { grid-area: role; }
  .accounts-table .status-cell { grid-area: status; justify-self: end; }
  .accounts-table .actions-cell { grid-area: actions; }
  .accounts-table .empty-actions { display: none; }
  .account-field-label { display: inline-block; min-width: 42px; font-size: 12px; color: var(--secondary); }
  .account-actions { justify-content: flex-start; border-top: 1px solid var(--line); padding-top: 5px; }
  .account-actions .text-btn { min-height: 36px; }
}
</style>
