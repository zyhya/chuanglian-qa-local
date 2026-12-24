<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  ArrowLeft,
  Bug,
  ClipboardList,
  Copy,
  Files,
  History,
  ListChecks,
  MessagesSquare,
  Monitor,
  Sparkles,
} from "lucide-vue-next";
import RequirementQuestions from "./RequirementQuestions.vue";
import TicketCases from "./TicketCases.vue";
import IssueTracking from "./IssueTracking.vue";
import ReportSources from "./ReportSources.vue";
import type { Catalog } from "./catalog";
import CaseWorkspace from "./CaseWorkspace.vue";
import TicketReport from "./TicketReport.vue";
import BatchReportPreview from "./BatchReportPreview.vue";
import { loadBatchReports, type BatchReport } from "./executionReports";
import { changed } from "./quality";
import TicketEnvironment from "./TicketEnvironment.vue";
import TicketOverview from "./TicketOverview.vue";
import TicketSubmitter from "./TicketSubmitter.vue";
import TicketChat from "./TicketChat.vue";
import TicketStatusBadge from "./TicketStatusBadge.vue";
import ReviewPreflightPanel from "./ReviewPreflightPanel.vue";
import DataPreparationPanel from "./DataPreparationPanel.vue";
import DataBudgetPanel from "./DataBudgetPanel.vue";
import {
  formatId,
  qaProgress,
  ticketSections,
  type TicketSection,
  type Ticket,
  type Space,
  type RepositoryUpdate,
} from "./tickets";
const props = defineProps<{
  ticket: Ticket;
  catalog: Catalog;
  space: Space;
  section: TicketSection;
  reportRef?: string;
  executionChatAllowed?: boolean;
  revisions: Record<string, string>;
  personal?: { listHref: string; backLabel: string; ticketHref: string; questionsOnly: boolean; fromInbox: boolean };
}>();
defineEmits<{ repeat: []; refreshTicket: []; repositorySaved: [update: RepositoryUpdate]; startDemo: []; selectDelivery: []; appendDemoEnvironments: [payload: { ticketId: number; environmentIds: number[] }] }>();
const statusTicket = computed(() => ({ ...props.ticket, status: props.ticket.executionStatus ?? props.ticket.status }));
const batchReports = ref<BatchReport[]>([]);
const batchReportError = ref("");
const preview = ref<BatchReport>();
const reportsByRef = computed(() => new Map(batchReports.value.map(report => [report.ref, report])));
watch(() => [
  props.section, props.space, props.ticket.id, props.ticket.updated, props.revisions.runs, changed.value,
] as const, async ([section], _, cleanup) => {
  if (section !== "runs") {
    batchReports.value = [];
    preview.value = undefined;
    return;
  }
  const controller = new AbortController();
  cleanup(() => controller.abort());
  batchReportError.value = "";
  try {
    const data = await loadBatchReports(props.space, props.ticket, controller.signal);
    if (!controller.signal.aborted) batchReports.value = data;
  } catch (error) {
    if (!controller.signal.aborted) batchReportError.value = (error as Error).message;
  }
}, { immediate: true });
function openReport(ref: string) {
  preview.value = reportsByRef.value.get(ref);
}
const icons = {
  details: ClipboardList,
  environment: Monitor,
  questions: MessagesSquare,
  cases: ListChecks,
  defects: Bug,
  runs: History,
  report: Files,
  ai: Sparkles,
};
const sections = computed(() => (Object.keys(ticketSections) as TicketSection[]).filter(k =>
  props.personal?.questionsOnly ? k === "questions" : !props.personal || k !== "ai",
));
function href(k: TicketSection) {
  const base = props.personal?.ticketHref ?? `#${props.space}/tickets/${props.ticket.id}`;
  return k === "details" && !props.personal?.fromInbox ? base : `${base}/${k}`;
}
</script>
<template>
  <article class="ticket-dossier">
    <header class="dossier-header">
      <a class="dossier-back" :href="personal?.listHref ?? `#${space}/tickets`"
        ><ArrowLeft :size="15" />{{ personal?.backLabel ?? "提测列表" }}</a
      >
      <div class="dossier-title">
        <div>
          <div class="dossier-id">
            <code>{{ formatId(ticket.id) }}</code>
            <TicketStatusBadge :ticket="statusTicket" />
            <small v-if="space === 'demo'">示例数据</small>
          </div>
          <h1>{{ ticket.title }}</h1>
          <p v-if="ticket.requirementQa" aria-live="polite">
            <a v-if="section !== 'questions'" class="text-btn" :href="href('questions')">{{ qaProgress(ticket.requirementQa) }}</a>
            <span v-else>{{ qaProgress(ticket.requirementQa) }}</span>
          </p>
          <p v-else-if="ticket.dispatch" class="muted">{{ ticket.dispatch.phase }}{{ ticket.dispatch.reason ? ' · '+ticket.dispatch.reason : '' }} {{ ticket.dispatch.blocker ? formatId(ticket.dispatch.blocker) : '' }}</p>
        </div>
        <button v-if="!personal" class="btn small" @click="$emit('repeat')">
          <Copy :size="15" />复制提测
        </button>
      </div>
    </header>
    <div class="dossier-layout">
      <nav class="dossier-nav" aria-label="本单页面">
        <a
          v-for="k in sections"
          :key="k"
          :href="href(k)"
          :aria-current="section === k ? 'page' : undefined"
        >
          <component :is="icons[k]" :size="17" aria-hidden="true" />{{
            ticketSections[k]
          }}
        </a>
      </nav>
      <div :key="section" class="ticket-stack dossier-content">
        <ReviewPreflightPanel v-if="(space === 'team' && ticket.reviewPreflight) || (space === 'demo' && ticket.reviewPreflightState === 'awaiting_start')"
          :ticket-id="ticket.id" :demo="space === 'demo'"
          :check="ticket.reviewPreflight ?? { state: 'awaiting_start', revision: 'demo', checks: [] }"
          :personal="!!personal" @refresh="$emit('refreshTicket')" @demo-start="$emit('startDemo')" @select-delivery="$emit('selectDelivery')" />
        <DataBudgetPanel v-if="(section === 'details' || section === 'cases' || personal?.fromInbox) && (space !== 'demo' || !!ticket.dataPreparation)"
          :ticket-id="ticket.id" :demo="space === 'demo'" :read-only="personal?.questionsOnly" />
        <DataPreparationPanel v-if="ticket.dataPreparation && (section === 'details' || section === 'cases' || personal?.fromInbox)"
          :ticket-id="ticket.id" :scope="ticket.preparationScope" :suite="ticket.resultSuite" :counts="ticket.result?.counts" :summary="ticket.dataPreparation" :demo-rows="ticket.demoDataPreparation" @retried="$emit('refreshTicket')" />
        <IssueTracking v-if="section === 'defects'" :personal="!!personal" :read-only="personal?.questionsOnly"
          :runs-href="href('runs')" :catalog="catalog" :ticket="ticket" :space="space"
          :revision="[revisions.runs,revisions.cases,revisions.activity].join('/')"
          @repository-saved="$emit('repositorySaved', $event)" />
        <template v-else-if="section === 'details'">
          <TicketOverview :ticket="ticket" :space="space" :personal="!!personal" />
          <TicketSubmitter v-if="space === 'team' && !personal" :ticket="ticket" />
        </template>
        <TicketEnvironment
          v-else-if="section === 'environment'" :read-only="!!personal"
          :ticket="ticket"
          :space="space"
          :catalog="catalog"
          @refresh="$emit('refreshTicket')"
          @append-demo="$emit('appendDemoEnvironments', { ticketId: ticket.id, environmentIds: $event })"
        />
        <TicketReport
          v-else-if="section === 'report'"
          :key="reportRef"
          :ticket="ticket"
          :space="space"
          :report-ref="reportRef"
          :revision="[revisions.cases, revisions.runs, revisions.questions, revisions.queue].join('/')"
        >
          <template #default="{ batch }">
            <ReportSources v-if="ticket.productId && !personal" :batch="batch" :catalog="catalog" :ticket="ticket" :space="space" :revision="[revisions.cases,revisions.runs].join('/')" />
          </template>
        </TicketReport>
        <section v-else-if="section === 'questions'" class="ticket-card">
          <h2>需求答疑</h2>
          <p v-if="ticket.sourceTicketId">本单沿用已确认的答疑结论。
            <a v-if="!personal" class="text-btn" :href="'#'+space+'/tickets/'+ticket.sourceTicketId+'/questions'">查看原单答疑</a>
          </p>
          <RequirementQuestions v-else :space="space" :ticket="ticket" :submitter="!!personal"
            @refresh-ticket="$emit('refreshTicket')" />
        </section>
        <TicketCases v-else-if="section === 'cases'" :read-only="!!personal"
          :can-report-defect="!personal || !personal.questionsOnly" :space="space" :ticket="ticket" :catalog="catalog" :revisions="revisions" />
        <TicketChat v-else-if="section === 'ai'" :space="space" :ticket-id="ticket.id"
          :demo-ticket="space === 'demo' ? ticket : undefined" :personal="!!personal" :execution-allowed="executionChatAllowed" />
        <CaseWorkspace v-else :space="space" :ticket="ticket" :revisions="revisions" :view="section"
          :reports="batchReports" :report-error="batchReportError" :read-only="!!personal" @view-report="openReport" />
        <IssueTracking v-if="(section === 'runs' || section === 'report') && ticket.productId" history :read-only="!!personal" :catalog="catalog" :ticket="ticket" :space="space" :revision="revisions.runs"
          :report-index="section === 'runs' ? reportsByRef : undefined" @view-report="openReport" />
        <BatchReportPreview v-if="section === 'runs' && preview"
          :ticket="ticket" :space="space" :report="preview" @close="preview = undefined" />
      </div>
    </div>
  </article>
</template>
