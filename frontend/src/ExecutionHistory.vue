<script setup lang="ts">
import { computed } from "vue";
import { ChevronRight } from "lucide-vue-next";
import WorkflowProgress from "./WorkflowProgress.vue";
import { groupExecutionHistory, type AttemptHistory, type BatchHistory } from "./executionHistory";
import { states, type Ticket } from "./tickets";

const props = defineProps<{ ticket: Ticket; batches?: BatchHistory[]; attempts?: AttemptHistory[]; team?: boolean }>();
const history = computed(() => groupExecutionHistory(props.ticket, props.batches ?? [], props.attempts ?? []));
const fmt = new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "Asia/Shanghai" });
</script>

<template>
  <section class="ticket-card execution-history">
    <h2>执行记录</h2>
    <p v-if="!history.rows.length" class="muted">暂无执行记录。</p>
    <details v-for="g in history.rows" :key="g.key" class="log-group">
      <summary>
        <ChevronRight class="disclosure" :size="16" aria-hidden="true" />
        <strong :title="g.systemId ? '系统记录 ID #' + g.systemId : undefined">{{ g.title }}</strong>
        <span v-if="g.status" class="badge" :class="g.status">{{ states[g.status] }}</span>
        <span class="meta"><span>{{ g.events.length }} 条记录</span><time>{{ fmt.format(g.at) }}</time></span>
      </summary>
      <div class="group-body">
        <WorkflowProgress v-if="team && g.key === history.currentAttemptKey" :ticket="ticket" />
        <ul v-if="g.events.length" class="timeline">
          <li v-for="(e, i) in g.events" :key="i"><i /><span>{{ e.text }}</span><time>{{ fmt.format(e.at) }}</time></li>
        </ul>
        <p v-else class="muted">该批次暂无执行日志。</p>
      </div>
    </details>
  </section>
</template>

<style scoped>
.log-group + .log-group {border-top:1px solid var(--line)}
.log-group > summary {display:flex;align-items:center;gap:9px;padding:12px 6px;cursor:pointer;list-style:none;border-radius:5px}
.log-group > summary::-webkit-details-marker {display:none}
.log-group > summary:hover {background:#f7f6fb}
.log-group > summary:focus-visible {outline:2px solid #806aca;outline-offset:-2px}
.disclosure {flex:none;color:var(--secondary)}
.log-group[open] > summary .disclosure {transform:rotate(90deg)}
.meta {display:flex;gap:14px;margin-left:auto;color:var(--muted);font-size:12px}
.group-body {padding:2px 6px 12px 30px}
@media(max-width:650px) {
  .log-group > summary {flex-wrap:wrap}
  .meta {flex-basis:100%;margin-left:25px}
  .group-body {padding-left:12px}
}
</style>
