<script setup lang="ts">
import { ref } from "vue";
import { ListChecks } from "lucide-vue-next";
import type { Catalog } from "./catalog";
import type { Space, Ticket } from "./tickets";
import CaseReview from "./CaseReview.vue";
import CaseWorkspace from "./CaseWorkspace.vue";
import "./ticketCases.css";

defineProps<{
  space: Space;
  ticket: Ticket;
  catalog: Catalog;
  revisions: Record<string, string>;
  readOnly?: boolean;
  canReportDefect?: boolean;
}>();
const mode = ref<"execute" | "review">("execute");
</script>

<template>
  <section class="ticket-card ticket-case-panel" aria-labelledby="ticket-cases-heading">
    <header class="ticket-cases-head">
      <h2 id="ticket-cases-heading"><ListChecks :size="21" aria-hidden="true" />测试用例</h2>
      <div v-if="ticket.productId && !readOnly && !ticket.sourceTicketId" class="ticket-case-modes" role="group" aria-label="测试用例视图">
        <button :aria-pressed="mode === 'execute'" @click="mode = 'execute'">用例执行</button>
        <button :aria-pressed="mode === 'review'" @click="mode = 'review'">用例评审</button>
      </div>
    </header>
    <KeepAlive>
      <CaseWorkspace v-if="mode === 'execute' || !ticket.productId"
        :space="space" :ticket="ticket" :revisions="revisions" view="cases" :reports="[]" report-error=""
        :read-only="readOnly" :can-report-defect="canReportDefect" @review="mode = 'review'" />
      <CaseReview v-else :catalog="catalog" :ticket="ticket" :space="space"
        :revision="[revisions.review, revisions.questions, revisions.cases, ticket.status].join('/')" />
    </KeepAlive>
  </section>
</template>
