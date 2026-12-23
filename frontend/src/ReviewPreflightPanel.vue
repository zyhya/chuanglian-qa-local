<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api } from "./api";
import { reviewPreflightLabels, type ReviewPreflight } from "./tickets";

const props = defineProps<{ ticketId: number; check: ReviewPreflight; personal?: boolean; demo?: boolean }>();
const emit = defineEmits<{ refresh: []; demoStart: []; selectDelivery: [] }>();
const confirmed = ref<number[]>([]);
const busy = ref(false);
const error = ref("");
const canRetry = computed(() => props.check.state !== "checking" && !busy.value);
const awaitingStart = computed(() => props.check.state === "awaiting_start");
const labels = { passed: "已通过", manual: "待人工核验", failed: "未通过" };

watch(() => props.check.revision, () => { confirmed.value = []; });

async function retry() {
  if (!canRetry.value) return;
  if (awaitingStart.value && props.demo) {
    emit("demoStart");
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    await api("tickets/" + props.ticketId + "/review-preflight", "POST", {
      revision: props.check.revision,
      manual: confirmed.value,
    });
    emit("refresh");
  } catch (err) {
    error.value = (err as Error).message;
    emit("refresh");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="ticket-card review-preflight" aria-labelledby="review-preflight-title">
    <div class="ticket-card-head">
      <h2 id="review-preflight-title">{{ reviewPreflightLabels[check.state] }}</h2>
      <div v-if="!personal && check.state !== 'checking'" class="review-preflight-actions">
        <button v-if="awaitingStart" type="button" class="btn small" @click="emit('selectDelivery')">按提测清单选测</button>
        <button type="button" class="btn small primary" :disabled="!canRetry" @click="retry">
          {{ awaitingStart ? "开始测试" : confirmed.length ? "确认核验并重新检查" : "重新检查" }}
        </button>
      </div>
    </div>
    <p class="muted" role="status">{{ awaitingStart
      ? "用例已评审。开发交付并确认测试版本就绪后，点击「开始测试」；检查通过后直接执行，缺少的数据在测试过程中按需创建，大批量数据会先请求确认。"
      : "两轮用例评审已通过。执行前检查通过后，原批次将自动继续。" }}</p>
    <ul v-if="check.checks.length">
      <li v-for="(item, index) in check.checks" :key="item.id ?? index + '/check'">
        <strong>{{ item.name }}</strong>
        <span class="badge" :class="item.state === 'manual' ? 'blocked' : item.state">{{ labels[item.state] }}</span>
        <span>{{ item.detail }}</span>
        <a v-if="!personal && item.href && item.state !== 'passed'" :href="item.href" class="text-btn">查看配置</a>
        <label v-if="item.state === 'manual' && item.id !== undefined">
          <input v-model="confirmed" :value="item.id" type="checkbox" :disabled="busy" />
          我已核验此终端
        </label>
      </li>
    </ul>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.review-preflight ul { display: grid; gap: 10px; padding: 0; margin: 14px 0 0; list-style: none; }
.review-preflight li { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.review-preflight label { display: inline-flex; align-items: center; gap: 5px; }
.review-preflight-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; justify-content: flex-end; }
</style>
