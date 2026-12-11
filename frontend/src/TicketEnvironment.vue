<script setup lang="ts">
import { ref } from "vue";
import { Settings2 } from "lucide-vue-next";
import { efforts, terminalNames } from "./catalog";
import { engineNames } from "./materials";
import type { Ticket, Space } from "./tickets";
import AccountInputs from "./AccountInputs.vue";
import { api } from "./api";
const props = defineProps<{ ticket: Ticket; space: Space; readOnly?: boolean }>();
const editLogin = ref(false),
  savedCount = ref(0),
  loginError = ref(""),
  saving = ref(false);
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
