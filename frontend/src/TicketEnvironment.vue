<script setup lang="ts">
import { computed, ref } from "vue";
import { Plus, Settings2 } from "lucide-vue-next";
import { efforts, terminalNames, type Catalog } from "./catalog";
import { engineNames } from "./materials";
import type { Ticket, Space } from "./tickets";
import AccountInputs from "./AccountInputs.vue";
import { api } from "./api";
const props = defineProps<{ ticket: Ticket; space: Space; catalog: Catalog; readOnly?: boolean }>();
const emit = defineEmits<{ refresh: []; appendDemo: [ids: number[]] }>();
const editLogin = ref(false),
  savedCount = ref(0),
  loginError = ref(""),
  saving = ref(false);
const appendIds = ref<number[]>([]);
const appendBusy = ref(false);
const appendError = ref("");
const appendNotice = ref("");
const active = computed(() => {
  const state = props.ticket.executionStatus ?? props.ticket.status;
  if (props.space === "demo") return ["queued", "running"].includes(state);
  return state === "running" || ["queued", "running"].includes(props.ticket.status) || Boolean(props.ticket.dispatch);
});
const candidateEnvironments = computed(() => {
  const selected = new Set([
    ...(props.ticket.environmentIds ?? []),
    ...(props.ticket.testEnvironments ?? []).map(env => env.id),
  ]);
  return props.catalog.environments.filter(env =>
    env.enabled && env.productId === props.ticket.productId && !selected.has(env.id),
  );
});
const canAppend = computed(() => !props.readOnly && Boolean(props.ticket.productId) &&
  (props.space === "demo" || props.ticket.accountSource === "environment") &&
  (candidateEnvironments.value.length > 0 || Boolean(appendNotice.value)));
const accountInputs = ref<InstanceType<typeof AccountInputs>>();
function closeLogin() {
  editLogin.value = false;
  loginError.value = "";
}
async function saveLogin() {
  if (saving.value) return;
  saving.value = true;
  loginError.value = "";
  try {
    const input = accountInputs.value?.getInput();
    if (!input || (!input.accounts.length && !input.sheet))
      throw new Error("请填写或导入至少一个测试账号");
    const payload = { fields: { testLogins: input.accounts } };
    let body: FormData | typeof payload = payload;
    if (input.sheet) {
      body = new FormData();
      body.set("submission", JSON.stringify(payload));
      body.set("accountSheet", input.sheet);
    }
    const result = await api(
      "tickets/" + props.ticket.id + "/test-accounts",
      "PUT",
      body,
    );
    savedCount.value = result.testLoginCount;
    closeLogin();
  } catch (e) {
    loginError.value = (e as Error).message;
  } finally {
    saving.value = false;
  }
}
async function appendEnvironments() {
  if (!appendIds.value.length || appendBusy.value || active.value) return;
  appendBusy.value = true;
  appendError.value = "";
  appendNotice.value = "";
  try {
    const ids = [...appendIds.value];
    if (props.space === "demo") {
      emit("appendDemo", ids);
      appendNotice.value = "示例工作区已追加所选辅助后台环境。";
    } else {
      await api("tickets/" + props.ticket.id + "/environments", "POST", { environmentIds: ids });
      appendNotice.value = "已追加所选辅助后台环境，后续执行会自动读取。";
      emit("refresh");
    }
    appendIds.value = [];
  } catch (e) {
    appendError.value = (e as Error).message;
  } finally {
    appendBusy.value = false;
  }
}
</script>
<template>
  <section class="ticket-card">
    <header class="ticket-card-head">
      <h2>测试环境</h2>
      <a
        v-if="ticket.productId && ticket.projectId && !readOnly"
        class="text-btn"
        :href="`#${space}/projects/${ticket.projectId}/products/${ticket.productId}/environments`"
        ><Settings2 :size="15" />维护产品环境</a
      >
    </header>
    <div v-for="e in ticket.testEnvironments" :key="e.id" class="endpoint-item">
      <div>
        <strong>{{ e.name }}</strong
        ><span
          >{{ terminalNames[e.terminal || ""] }} · {{ e.environment }}</span
        >
      </div>
      <a
        v-if="/^https?:\/\//i.test(e.entry || '')"
        :href="e.entry"
        target="_blank"
        rel="noreferrer"
        >{{ e.entry }}</a
      >
      <p v-else>{{ e.entry }}</p>
      <small v-if="e.device">{{ e.device }}</small>
      <small v-if="ticket.accountSource === 'environment'"
        >{{ e.enabled ? "" : "已停用 · "
        }}{{ e.testLoginCount || 0 }} 个环境账号</small
      >
    </div>
    <p v-if="!ticket.testEnvironments?.length" class="field-help">
      {{ ticket.target || "历史单未记录终端" }}
    </p>
    <p v-if="ticket.accountSource === 'environment'" class="field-help">
      执行器在每次任务启动时读取所选终端的地址和账号。
    </p>
  </section>
  <section v-if="canAppend" class="ticket-card append-environments">
    <header class="ticket-card-head">
      <h2>追加辅助后台环境</h2>
    </header>
    <p class="field-help">
      为已有提测单补充用户管理中心、产品管理平台等后台入口。追加后，后续启动的执行任务会自动读取这些环境及其账号；已启动的批次不受影响。
    </p>
    <div v-if="candidateEnvironments.length" class="append-list" role="group" aria-label="可追加的辅助后台环境">
      <label v-for="env in candidateEnvironments" :key="env.id" class="append-option" :class="{ checked: appendIds.includes(env.id) }">
        <input v-model="appendIds" type="checkbox" :value="env.id" :disabled="appendBusy || active" />
        <span>
          <strong>{{ env.name }}</strong>
          <small>#{{ env.id }} · {{ terminalNames[env.terminal || ""] || env.terminal }} · {{ env.testLoginCount || 0 }} 个环境账号</small>
          <code v-if="env.entry">{{ env.entry }}</code>
        </span>
      </label>
    </div>
    <p v-if="active" class="field-help">当前有任务正在执行，等结束后才能追加辅助后台环境。</p>
    <p v-if="appendError" class="error" role="alert">{{ appendError }}</p>
    <p v-if="appendNotice" class="notice" role="status">{{ appendNotice }}</p>
    <div v-if="candidateEnvironments.length" class="append-actions">
      <button type="button" class="btn primary small" :disabled="appendBusy || active || !appendIds.length" @click="appendEnvironments">
        <Plus :size="14" aria-hidden="true" />{{ appendBusy ? "追加中…" : "追加所选环境" }}
      </button>
    </div>
  </section>
  <section class="ticket-card">
    <h2>执行配置</h2>
    <dl class="ticket-facts">
      <dt>执行器名称</dt>
      <dd>{{ ticket.execution?.agentName || "历史默认 Agent" }}</dd>
      <dt>Agent</dt><dd>{{ ticket.execution?.agentType === "zcode" ? "ZCode" : "Codex" }}</dd>
      <dt>执行模型</dt>
      <dd>
        {{ ticket.execution?.modelName || "Codex 默认模型" }}
        {{ ticket.execution?.code }}
        {{ efforts[ticket.execution?.effort || ""] }}
      </dd>
      <dt>工作流 Skill</dt>
      <dd>{{ [ticket.execution?.skillName || "a-e2e-test-workflow", ticket.execution?.skillVersion, ticket.execution?.skillDigest?.slice(0,8)].filter(Boolean).join(" · ") }}</dd>
      <template v-if="ticket.execution?.instructions"
        ><dt>测试关注点</dt>
        <dd>{{ ticket.execution.instructions }}</dd></template
      >
      <template v-if="ticket.databases?.length"
        ><dt>数据核对连接</dt>
        <dd v-for="db in ticket.databases" :key="db.id">
          {{ db.name }} · {{ engineNames[db.engine] }} / {{ db.database }}
        </dd></template
      >
    </dl>
  </section>
  <section
    v-if="space === 'team' && ticket.accountSource !== 'environment'"
    class="ticket-card"
  >
    <details v-if="ticket.testAccounts?.length" class="legacy-account-map">
      <summary>查看原单账号与环境关联</summary>
      <ul>
        <li v-for="a in ticket.testAccounts" :key="a.index">
          账号 {{ a.index }} ·
          {{
            [
              a.role,
              a.organization,
              ticket.testEnvironments?.find((e) => e.id === a.environmentId)
                ?.name || "原单测试地址",
            ]
              .filter(Boolean)
              .join(" · ")
          }}
        </li>
      </ul>
    </details>
    <div class="case-toolbar">
      <h4>测试环境登录</h4>
      <button v-if="!readOnly && !editLogin" class="text-btn" @click="editLogin = true">
        {{
          ticket.hasTestLogin || savedCount ? "更新测试账号" : "补录测试账号"
        }}
      </button>
    </div>
    <p v-if="!editLogin" class="muted">
      {{
        ticket.hasTestLogin || savedCount
          ? "已配置 " + (savedCount || ticket.testLoginCount) + " 个测试账号"
          : "尚未配置测试账号"
      }}
    </p>
    <form v-else class="case-login" @submit.prevent="saveLogin">
      <AccountInputs
        :environments="ticket.testEnvironments"
        ref="accountInputs"
      />
      <p class="field-help">
        同账号、同所属组织会更新密码和角色，其余账号保留。保存后对后续启动的任务生效。
      </p>
      <p v-if="loginError" class="error" role="alert">{{ loginError }}</p>
      <div class="case-assets">
        <button type="submit" class="btn primary small" :disabled="saving">
          保存测试账号</button
        ><button
          type="button"
          class="btn small"
          :disabled="saving"
          @click="closeLogin"
        >
          取消
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.append-list { display: grid; gap: 8px; margin: 12px 0; }
.append-option {
  display: flex; align-items: flex-start; gap: 9px; padding: 10px 12px;
  border: 1px solid var(--line); border-radius: 8px; background: var(--surface); cursor: pointer;
}
.append-option.checked { border-color: #c5baea; background: var(--purple-soft, #f7f5ff); }
.append-option input { flex: none; width: 15px; height: 15px; margin: 3px 0 0; accent-color: var(--accent); }
.append-option span { display: grid; gap: 3px; min-width: 0; }
.append-option strong { font-size: 14px; }
.append-option small { color: var(--secondary); font-size: 12px; }
.append-option code { overflow-wrap: anywhere; color: var(--secondary); font-size: 11px; }
.append-actions { display: flex; justify-content: flex-end; }
</style>
