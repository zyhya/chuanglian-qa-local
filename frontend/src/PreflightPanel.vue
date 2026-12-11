<script setup lang="ts">
import { ref, watch } from "vue";
import { api } from "./api";
import type { Space } from "./tickets";
import type { Entry } from "./catalog";
const p = defineProps<{
  space: Space;
  projectId?: number;
  productId?: number;
  agentId?: number;
  environments: Pick<Entry, "id" | "name" | "entry">[];
  messageFeedback?: boolean;
  submitter?: boolean;
}>();
const emit = defineEmits<{ ready: [boolean]; validationError: [message: string] }>();
type Check = {
  id?: number;
  name: string;
  state: string;
  detail: string;
  href: string;
};
const rows = ref<Check[]>([]),
  manual = ref<number[]>([]),
  busy = ref(false),
  error = ref("");
let sequence = 0;
watch(
  () =>
    JSON.stringify([
      p.space,
      p.agentId,
      p.projectId,
      p.productId,
      p.environments.map((e) => [e.id, e.entry]),
    ]),
  () => {
    sequence++;
    rows.value = [];
    manual.value = [];
    busy.value = false;
    emit("ready", false);
  },
);
async function check(notify = false) {
  const n = ++sequence;
  busy.value = true;
  error.value = "";
  emit("ready", false);
  try {
    if (!p.projectId || !p.productId || !p.agentId || !p.environments.length)
      throw Error("请先选择产品、测试终端和执行器");
    const data =
      p.space === "team"
        ? await api(p.submitter ? "submitter/preflight" : "preflight", "POST", {
            projectId: p.projectId,
            productId: p.productId,
            agentId: p.agentId,
            environmentIds: p.environments.map((e) => e.id),
            manual: manual.value,
          })
        : {
            ok: true,
            checks: [
              { name: "示例执行器", state: "passed", detail: "可接单" },
              ...p.environments.map((e) => ({
                name: e.name,
                state: "passed",
                detail: "模拟入口和账号检查通过",
              })),
            ],
          };
    if (n === sequence) {
      rows.value = data.checks;
      emit("ready", data.ok);
      if (notify && !data.ok) emit("validationError", "请完成所选终端和执行器的执行前检查");
    }
    return n === sequence && data.ok;
  } catch (e) {
    if (n === sequence) {
      const message = (e as Error).message;
      if (notify && p.messageFeedback) emit("validationError", message);
      else error.value = message;
    }
    return false;
  } finally {
    if (n === sequence) busy.value = false;
  }
}
defineExpose({ check });
</script>
<template>
  <div class="quality-check">
    <div class="case-toolbar">
      <strong>执行前检查</strong
      ><button type="button" class="btn small" :disabled="busy" @click="check(messageFeedback)">
        {{ busy ? "检查中…" : "检查环境与执行器" }}
      </button>
    </div>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <div v-for="r in rows" :key="r.name" class="check-row">
      <b>{{ r.name }}</b
      ><span>{{ r.detail }}</span>
      <label v-if="r.state === 'manual' && r.id"
        ><input
          type="checkbox"
          v-model="manual"
          :value="r.id"
        />已人工核验</label
      >
      <a v-if="r.state !== 'passed' && r.href" :href="r.href">配置</a>
    </div>
  </div>
</template>
