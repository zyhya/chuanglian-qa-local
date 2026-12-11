<script setup lang="ts">
import { computed } from "vue";
import { RefreshCw, Settings2 } from "lucide-vue-next";
import { runtimeNames, type ExecutorStatus } from "./catalog";

const props = defineProps<{ profiles: ExecutorStatus[]; demo: boolean; loaded: boolean; connected: boolean; loading: boolean; checked: string }>();
defineEmits<{ refresh: [] }>();
const ready = computed(() => props.profiles.filter(p => p.status === "ready").length);
const labels = { ready: "可接单", setup: "待配置", disabled: "已停用", checking: "检查中", demo: "示例" };
</script>
<template>
  <section class="panel executor-status" aria-label="执行器接单状态">
    <header>
      <div>
        <h2>已配置的执行器</h2>
        <p v-if="demo">示例工作区 · 模拟执行</p>
        <p v-else-if="loaded && connected">共 {{ profiles.length }} 个<span class="executor-summary-separator">·</span>{{ ready }} 个可接单</p>
      </div>
      <div class="executor-actions">
        <button v-if="!demo" class="btn" type="button" :disabled="loading" @click="$emit('refresh')">
          <RefreshCw :size="15" aria-hidden="true" />{{ loading ? "刷新中…" : "刷新状态" }}
        </button>
        <a class="btn" :href="demo ? '#demo/agents' : '#team/agents'"><Settings2 :size="15" />管理执行器</a>
      </div>
    </header>
    <p v-if="!demo && !connected" class="status-empty" role="status">
      {{ loading ? "正在连接平台服务…" : "暂时无法读取执行器状态，可刷新重试。" }}
    </p>
    <p v-else-if="!loaded" class="status-empty" role="status">正在读取执行器…</p>
    <p v-else-if="!profiles.length" class="status-empty">还没有执行器，可在「管理执行器」中创建。</p>
    <table v-else aria-label="已维护的执行器">
      <thead><tr><th scope="col">执行器名称</th><th scope="col">状态</th><th scope="col">Agent</th><th scope="col">模型</th><th scope="col">Skill</th></tr></thead>
      <tbody><tr v-for="p in profiles" :key="p.id">
        <td data-label="执行器"><div class="profile-name"><strong>{{ p.name }}</strong><span v-if="p.isDefault" class="status-default">默认</span></div></td>
        <td data-label="状态"><span class="status-pill" :class="p.status"><i />{{ labels[p.status] }}</span>
          <small v-if="p.reason">{{ p.reason }}</small></td>
        <td data-label="Agent">{{ runtimeNames[p.agentType] }}</td>
        <td data-label="模型">{{ p.modelName }}<small v-if="p.modelCode && p.modelCode !== p.modelName">{{ p.modelCode }}</small></td>
        <td data-label="Skill">{{ p.skillName }}<small v-if="p.skillVersion">版本 {{ p.skillVersion }}</small></td>
      </tr></tbody>
    </table>
    <footer v-if="!demo && connected && checked">最近检查 {{ checked }}</footer>
  </section>
</template>
<style scoped>
.executor-status { overflow: hidden; }
.executor-status header { display:flex; align-items:center; justify-content:space-between; gap:16px; padding:22px 24px; }
.executor-actions { display:flex; flex-wrap:wrap; justify-content:flex-end; gap:8px; }
.executor-status h2 { margin:0; font-size:18px; }
.executor-status header p, .executor-status footer, .status-empty { color:var(--muted, #626b80); font-size:13px; }
.executor-status header p { margin:6px 0 0; }
.executor-summary-separator { margin:0 8px; }
.executor-status table { width:100%; table-layout:fixed; border-collapse:collapse; white-space:normal; font-size:14px; }
.executor-status th:nth-child(1) { width:22%; }
.executor-status th:nth-child(2) { width:26%; }
.executor-status th:nth-child(3) { width:12%; }
.executor-status th:nth-child(4) { width:18%; }
.executor-status th { font-size:12px; font-weight:600; background:#f8f9fc; color:#586079; }
.executor-status th, .executor-status td { padding:14px 16px; border-top:1px solid #e6e8f0; text-align:left; vertical-align:top; }
.executor-status th:first-child, .executor-status td:first-child { padding-left:24px; }
.executor-status th:last-child,.executor-status td:last-child { text-align:left; padding-right:24px; }
.executor-status td { overflow-wrap:anywhere; color:var(--ink, #282936); }
.executor-status tbody tr { cursor:default; }
.profile-name { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 8px; }
.executor-status small { display:block; font-size:12px; line-height:1.55; margin-top:5px; color:#606b81; max-width:24em; }
.status-default { display:inline-block; white-space:nowrap; font-size:11px; font-weight:600; color:#5947ae; background:#f1edff; border-radius:4px; padding:2px 6px; }
.status-pill { display:inline-flex; align-items:center; gap:6px; white-space:nowrap; font-size:12px; font-weight:600; border-radius:5px; padding:3px 8px; color:#536078; background:#edf0f5; }
.status-pill i { width:6px; height:6px; border-radius:50%; background:currentColor; }
.status-pill.ready { color:#077453; background:#e7f6ef; }
.status-pill.setup { color:#855017; background:#fff2db; }
.executor-status footer { border-top:1px solid #e6e8f0; padding:12px 24px; font-size:12px; }
.status-empty { padding:16px 24px; margin:0; }
@media(max-width:780px) {
  .executor-status header {padding:16px;}
  .executor-status table,.executor-status tbody,.executor-status tr {display:block;width:100%;min-width:0;}
  .executor-status thead {display:none;}
  .executor-status tr {border-top:1px solid #e6e8f0; padding:10px 16px;}
  .executor-status td,.executor-status td:first-child,.executor-status td:last-child {display:grid;grid-template-columns:65px minmax(0,1fr);padding:5px 0;border:0;min-width:0;text-align:left;align-items:start;}
  .executor-status td::before {content:attr(data-label);color:#636d80;font-size:12px;grid-row:1 / span 2;}
  .executor-status td > * {justify-self:start;}
  .executor-status td small {grid-column:2;max-width:100%;}
}
</style>
