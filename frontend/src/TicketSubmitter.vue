<script setup lang="ts">
import { ref, watch } from "vue";
import { api } from "./api";
import type { Submitter, Ticket } from "./tickets";

const props = defineProps<{ ticket: Ticket }>();
const options = ref<Submitter[]>([]);
const assigned = ref(props.ticket.submitter);
const selected = ref<number | null>(assigned.value?.id ?? null);
const opened = ref(false);
const busy = ref(false);
const error = ref("");
const notice = ref("");
watch(() => props.ticket.submitter?.id, () => {
  if (opened.value) return;
  assigned.value = props.ticket.submitter;
  selected.value = assigned.value?.id ?? null;
});
async function start() {
  opened.value = true;
  error.value = notice.value = "";
  try {
    options.value = (await api("submitter-options")).filter((account: Submitter) => account.enabled || account.id === assigned.value?.id);
  } catch (e) { error.value = (e as Error).message; }
}
async function save() {
  busy.value = true;
  error.value = "";
  try {
    const result = await api("tickets/" + props.ticket.id + "/submitter", "PUT", { accountId: selected.value });
    assigned.value = result.submitter ?? undefined;
    opened.value = false;
    notice.value = assigned.value ? "已绑定提测人账号，待回复的问题会发送站内通知。" : "已解除绑定。";
  } catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
</script>

<template>
  <section class="ticket-card">
    <div class="ticket-card-head">
      <h2>提测人账号</h2>
      <button v-if="!opened" type="button" class="btn small" @click="start">绑定提测人</button>
    </div>
    <p v-if="assigned">{{ assigned.displayName }} · {{ assigned.username }}</p>
    <p v-else class="muted">绑定账号后，提测人可接收站内通知并回复需求问题。</p>
    <form v-if="opened" class="case-toolbar" @submit.prevent="save">
      <label>接收账号 <select v-model="selected" :disabled="busy">
        <option :value="null">未绑定</option>
        <option v-for="a in options" :key="a.id" :value="a.id" :disabled="!a.enabled">{{ a.displayName }} · {{ a.username }}</option>
      </select></label>
      <button class="btn small primary" :disabled="busy || selected === (assigned?.id ?? null)">保存绑定</button>
      <button class="btn small" type="button" :disabled="busy" @click="opened = false; selected = assigned?.id ?? null">取消</button>
      <a v-if="!options.length" href="#team/accounts">新增账号</a>
    </form>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
  </section>
</template>
