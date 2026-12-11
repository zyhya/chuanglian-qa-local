<script setup lang="ts">
import { ref } from "vue";
import { api } from "./api";
import type { Entry } from "./catalog";
const props = defineProps<{environments?: Entry[]; environmentEditor?: boolean}>();
import type { TestAccount } from "./tickets";

const empty = (): TestAccount => ({
  username: "",
  password: "",
  role: "",
  organization: "",
});
const rows = ref([empty()]),
  imported = ref<Omit<TestAccount, "password">[]>([]),
  sheet = ref<File>();
const parsing = ref(false),
  error = ref("");
let revision = 0;
function removeSheet() {
  revision++;
  sheet.value = undefined;
  imported.value = [];
  error.value = "";
  parsing.value = false;
}
async function preview(event: Event) {
  const input = event.target as HTMLInputElement,
    file = input.files?.[0];
  input.value = "";
  if (!file) return;
  removeSheet();
  const version = revision;
  sheet.value = file;
  parsing.value = true;
  try {
    if (file.size > 1024 * 1024) throw new Error("账号表最多 1 MB");
    const form = new FormData();
    form.set("submission", JSON.stringify({ fields: {} }));
    form.set("accountSheet", file);
    const result = await api("test-accounts/preview", "POST", form);
    if (version === revision) imported.value = result.accounts;
  } catch (e) {
    if (version === revision) error.value = (e as Error).message;
  } finally {
    if (version === revision) parsing.value = false;
  }
}
function getInput() {
  if (parsing.value) throw new Error("账号表正在读取，请稍候");
  if (error.value) throw new Error(error.value);
  const accounts = rows.value.filter((a) => Object.values(a).some(Boolean));
  if (accounts.some((a) => !a.username.trim() || !a.password))
    throw new Error("每行测试账号和密码都需要填写");
  const all = [...accounts, ...imported.value];
  if (props.environments?.length && all.some(a=>!props.environments?.some(e=>e.id===a.environmentId))) throw new Error("请为每个账号关联本单已选环境，账号表可填写环境编号");
  if (all.length > 200) throw new Error("每单最多 200 个测试账号");
  const keys = all.map((a) =>
    JSON.stringify([a.username.trim(), a.organization.trim(), a.environmentId]),
  );
  if (new Set(keys).size !== keys.length)
    throw new Error("同一所属组织内存在重复测试账号");
  return { accounts, sheet: sheet.value };
}
function editAccount(account: Omit<TestAccount,"password">) {
  const values = {username: account.username, role: account.role, organization: account.organization, password: ""};
  const pos = rows.value.findIndex(row => row.username === account.username && row.organization === account.organization);
  if (pos >= 0) rows.value[pos] = values;
  else if (!rows.value[0].username && !rows.value[0].password) rows.value[0] = values;
  else rows.value.push(values);
}
defineExpose({ getInput, editAccount });
</script>
<template>
  <fieldset class="input-group">
    <legend>测试账号</legend>
    <div v-for="(row, i) in rows" :key="i" class="account-row">
      <div class="form-grid">
        <label v-if="props.environments?.length" class="field">适用测试端环境<select v-model="row.environmentId" :required="!!row.username || !!row.password"><option :value="undefined" disabled>请选择账号适用环境</option><option v-for="e in props.environments" :value="e.id" :key="e.id">#{{e.id}} · {{e.name}} · {{e.environment}}</option></select></label>
        <label class="field"
          >测试账号<input
            v-model.trim="row.username"
            maxlength="256"
            autocomplete="off"
            placeholder="业务系统登录名"
        /></label>
        <label class="field"
          >测试密码<input
            v-model="row.password"
            type="password"
            maxlength="1024"
            autocomplete="new-password"
            placeholder="登录密码"
        /></label>
        <label class="field"
          >角色<input
            v-model.trim="row.role"
            maxlength="120"
            placeholder="选填，如课程管理员"
        /></label>
        <label class="field"
          >所属组织<input
            v-model.trim="row.organization"
            maxlength="256"
            placeholder="选填，如教务处"
        /></label>
      </div>
      <button
        v-if="rows.length > 1"
        type="button"
        class="text-btn"
        :aria-label="'移除第 ' + (i + 1) + ' 行账号'"
        @click="rows.splice(i, 1)"
      >
        移除此行
      </button>
    </div>
    <div class="case-assets">
      <button type="button" class="btn small" @click="rows.push(empty())">
        添加一行
      </button>
      <label class="btn small account-import"
        >导入账号表<input
          type="file"
          accept=".xlsx,.csv"
          aria-label="导入账号表"
          @change="preview"
      /></label>
      <a class="text-btn" :href="'/api/test-accounts/template' + (environmentEditor ? '?for_environment=true' : '')" download
        >下载 Excel 模板</a
      >
    </div>
    <p class="field-help">
      支持 Excel（.xlsx，读取第一个工作表）和 UTF-8 CSV，文件最多 1 MB。
      测试账号、测试密码为必填列，角色和所属组织选填。{{ environmentEditor ? '账号将绑定当前环境，同登录名、同组织的记录会更新。' : '多端提测还需填写环境编号。' }}
    </p>
    <div v-if="sheet" class="account-preview">
      <span
        >{{ sheet.name }} ·
        {{
          parsing ? "读取中…" : error ? "导入失败" : imported.length + " 个账号"
        }}</span
      >
      <button type="button" class="text-btn" @click="removeSheet">
        移除账号表
      </button>
      <details v-if="imported.length">
        <summary>查看导入账号</summary>
        <ul>
          <li v-for="(a, i) in imported" :key="i">
            {{
              [a.username, a.role, a.organization].filter(Boolean).join(" · ")
            }}
          </li>
        </ul>
      </details>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
  </fieldset>
</template>
