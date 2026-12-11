<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { api } from "./api";
import { createUuid } from "./uuid";
import type { Space } from "./tickets";

type Approval = { id: string; title: string; description: string };
type Turn = {
  id: number; question: string; status: "running" | "completed" | "failed" | "interrupted";
  answer: string; error: string; created: number; updates: { kind: string; text: string }[];
  ready?: boolean; progress?: string; preview?: string; approvals?: Approval[];
};
type State = { turns: Turn[]; workspace: string; unavailable: string; executor?: string };

const props = defineProps<{ ticketId: number; space: Space }>();
const demo = props.space === "demo";
const path = "tickets/" + props.ticketId + "/ai-chat/execution";
const key = "chuanglian.qa.demo.execution-chat." + props.ticketId;
const names = { running: "执行中", completed: "已完成", failed: "执行异常", interrupted: "已停止" };
const history = ref<State>();
const draft = ref("");
const error = ref("");
const busy = ref(false);
const active = computed(() => history.value?.turns.find(turn => turn.status === "running"));
const controller = new AbortController();
let timer = 0;
let reading = false;
let attempt: { text: string; requestId: string } | undefined;

function demoRead(): State {
  const turns = JSON.parse(localStorage.getItem(key) ?? "[]") as Turn[];
  const current = turns.find(turn => turn.status === "running");
  if (current && !current.approvals?.length && Date.now() - current.created > 1200) {
    current.status = "completed";
    current.answer = "示例任务已完成。团队工作区会在这里回传实际执行结果。";
    localStorage.setItem(key, JSON.stringify(turns));
  }
  return { turns, workspace: "示例工作区", unavailable: "" };
}

async function load() {
  if (reading || controller.signal.aborted) return;
  reading = true;
  try {
    history.value = demo ? demoRead() : await api(path, "GET", undefined, controller.signal);
  } catch (err) {
    if (!controller.signal.aborted) error.value = (err as Error).message;
  } finally {
    reading = false;
  }
}

async function control(operation: "steer" | "interrupt" | "approve", fields: { text?: string; approvalId?: string; accept?: boolean } = {}) {
  const turn = active.value;
  if (!turn || busy.value) return false;
  busy.value = true;
  error.value = "";
  try {
    if (demo) {
      const { turns } = demoRead();
      const entry = turns.find(item => item.id === turn.id && item.status === "running");
      if (!entry) throw Error("该示例任务已结束。");
      if (operation === "interrupt") entry.status = "interrupted";
      if (operation === "steer") entry.updates.push({ kind: "补充说明", text: fields.text ?? "" });
      if (operation === "approve") {
        entry.approvals = [];
        entry.updates.push({ kind: fields.accept ? "确认" : "拒绝", text: "示例平台操作" });
      }
      localStorage.setItem(key, JSON.stringify(turns));
    } else {
      await api(path + "/" + turn.id + "/control", "POST", { operation, ...fields }, controller.signal);
    }
    await load();
    return true;
  } catch (err) {
    if (!controller.signal.aborted) error.value = (err as Error).message;
    return false;
  } finally {
    busy.value = false;
  }
}

async function send() {
  const text = draft.value.trim();
  if (busy.value || !text || !history.value || history.value.unavailable) return;
  if (active.value) {
    if (await control("steer", { text }) && draft.value.trim() === text) draft.value = "";
    return;
  }
  busy.value = true;
  error.value = "";
  if (attempt?.text !== text) attempt = { text, requestId: createUuid() };
  try {
    if (demo) {
      const { turns } = demoRead();
      turns.push({ id: (turns.at(-1)?.id ?? 0) + 1, question: text, status: "running", created: Date.now(),
        answer: "", error: "", updates: [], ready: true, progress: "模拟执行",
        approvals: /发布|提交|停止|执行|补数|重跑/.test(text)
          ? [{ id: "demo", title: "确认示例操作", description: text }] : [] });
      localStorage.setItem(key, JSON.stringify(turns));
    } else {
      const turn: Turn = await api(path, "POST", attempt, controller.signal);
      if (history.value && !history.value.turns.some(item => item.id === turn.id)) history.value.turns.push(turn);
    }
    attempt = undefined;
    if (draft.value.trim() === text) draft.value = "";
    await load();
  } catch (err) {
    if (!controller.signal.aborted) error.value = (err as Error).message;
  } finally {
    busy.value = false;
  }
}

onMounted(() => {
  void load();
  timer = window.setInterval(() => { if (!document.hidden) void load(); }, 1800);
});
onBeforeUnmount(() => {
  controller.abort();
  window.clearInterval(timer);
});
</script>

<template>
  <section class="execution-chat" aria-label="小测执行模式">
    <div class="execution-chat-header">
      <p class="muted">{{ demo ? "示例工作区 · 模拟执行" : [history?.executor, history?.workspace].filter(Boolean).join(" · ") || "正在读取执行工作区…" }}</p>
      <button v-if="active" type="button" class="text-btn danger" :disabled="busy" @click="control('interrupt')">停止此对话任务</button>
    </div>
    <p v-if="history?.unavailable || error" class="error" role="alert">{{ history?.unavailable || error }}</p>
    <p v-if="history && !history.turns.length" class="muted">描述要处理的任务，例如核对冒烟阻塞、准备测试数据，或修改平台代码并验证。</p>
    <ol v-if="history?.turns.length" class="execution-turns" aria-label="执行记录">
      <li v-for="turn in history.turns" :key="turn.id" class="execution-turn">
        <p class="execution-question">{{ turn.question }}</p>
        <p class="muted">{{ names[turn.status] }}<template v-if="turn.status === 'running' && turn.progress"> · {{ turn.progress }}</template></p>
        <p v-for="(update, i) in turn.updates" :key="i" class="muted">{{ update.kind }} · {{ update.text }}</p>
        <p v-if="turn.answer || turn.preview" class="execution-answer">{{ turn.answer || turn.preview }}</p>
        <p v-if="turn.error" class="error">{{ turn.error }}</p>
        <div v-for="approval in turn.approvals" :key="approval.id" class="execution-approval">
          <strong>{{ approval.title }}</strong>
          <pre>{{ approval.description }}</pre>
          <div class="execution-actions">
            <button class="btn small" type="button" :disabled="busy" @click="control('approve', { approvalId: approval.id, accept: false })">拒绝</button>
            <button class="btn primary small" type="button" :disabled="busy" @click="control('approve', { approvalId: approval.id, accept: true })">确认本次操作</button>
          </div>
        </div>
      </li>
    </ol>
    <form class="execution-form" @submit.prevent="send">
      <label :for="'execution-input-' + ticketId">{{ active ? "给执行器补充说明" : "交给小测执行" }}</label>
      <textarea :id="'execution-input-' + ticketId" v-model="draft" rows="3" maxlength="8000"
        :disabled="!history || !!history.unavailable" :placeholder="active ? '描述本次任务要补充的内容' : '描述任务和操作范围'" />
      <button class="btn primary small" type="submit" :disabled="busy || !draft.trim() || !history || !!history.unavailable || (active && !active.ready)">
        {{ active ? "发送补充说明" : "开始执行" }}
      </button>
    </form>
  </section>
</template>

<style scoped>
.execution-chat,.execution-form,.execution-turn { display:grid; gap:10px; }
.execution-chat-header,.execution-actions { display:flex; gap:10px; align-items:center; justify-content:space-between; flex-wrap:wrap; }
.execution-chat p { margin:0; overflow-wrap:anywhere; }
.execution-turns { display:grid; gap:10px; list-style:none; margin:0; padding:0; }
.execution-turn,.execution-approval { border:1px solid var(--line); border-radius:10px; padding:12px; }
.execution-question,.execution-answer,.execution-approval pre { white-space:pre-wrap; overflow-wrap:anywhere; }
.execution-question { font-weight:600; }
.execution-actions { justify-content:flex-end; }
.execution-form button { justify-self:end; }
.execution-form textarea { width:100%; box-sizing:border-box; }
</style>
