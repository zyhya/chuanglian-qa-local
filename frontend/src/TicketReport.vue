<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { Download, Eye, FileText } from "lucide-vue-next";
import BatchReportPreview from "./BatchReportPreview.vue";
import TicketStatusBadge from "./TicketStatusBadge.vue";
import { api } from "./api";
import type { FailureDetail } from "./demo";
import { changed, type ReportRow } from "./quality";
import { demoReportHtml, demoReportRows, failureDetails, loadBatchReports, loadOverallReport, overallRef, reportCounts, reportFileUrl, reportPath, type BatchReport } from "./executionReports";
import { states, fileTypes, formatId, type FileKind, type Ticket, type Space } from "./tickets";

const props = defineProps<{ ticket: Ticket; space: Space; revision: string; reportRef?: string }>();
const reports = ref<BatchReport[]>([]);
const batch = ref(props.reportRef ?? overallRef);
const report = computed(() => reports.value.find(r => r.ref === batch.value));
const overall = computed(() => batch.value === overallRef);
const reportTicket = computed(() => ({
  ...props.ticket,
  status: props.ticket.executionStatus ?? props.ticket.status,
  acceptance: report.value?.acceptance ?? props.ticket.acceptance,
}));
const preview = ref(false);
const failures = ref<FailureDetail[]>([]);
const demoRows = ref<ReportRow[]>([]);
const listLoading = ref(false);
const detailLoading = ref(false);
const listError = ref("");
const detailError = ref("");
const failureSection = ref<HTMLElement>();
const date = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Shanghai" });
const counts = computed(() => reportCounts(report.value));

watch(() => [props.space, props.ticket.id] as const, () => {
  reports.value = [];
  batch.value = props.reportRef ?? overallRef;
  preview.value = false;
}, { flush: "sync" });
watch(() => props.reportRef, ref => { batch.value = ref ?? overallRef; });
watch(() => [props.space, props.ticket.id, props.ticket.updated, props.revision, changed.value], async (_, __, cleanup) => {
  const controller = new AbortController();
  cleanup(() => controller.abort());
  listLoading.value = true;
  listError.value = "";
  try {
    const [summary, history] = await Promise.all([
      loadOverallReport(props.space, props.ticket, controller.signal),
      loadBatchReports(props.space, props.ticket, controller.signal),
    ]);
    if (controller.signal.aborted) return;
    reports.value = [summary, ...history];
    if (!reports.value.some(r => r.ref === batch.value)) batch.value = overallRef;
  } catch (error) {
    if (!controller.signal.aborted) listError.value = (error as Error).message;
  } finally {
    if (!controller.signal.aborted) listLoading.value = false;
  }
}, { immediate: true });

watch(() => [props.space, props.ticket.id, batch.value, report.value?.counts?.failed, report.value?.reportReady, props.revision, changed.value] as const,
  async ([space, id, ref, failed, ready], previous, cleanup) => {
    const controller = new AbortController();
    cleanup(() => controller.abort());
    if (ref !== previous?.[2]) preview.value = false;
    failures.value = [];
    demoRows.value = [];
    detailError.value = "";
    detailLoading.value = false;
    if (!ref || ready === false || (space === "team" && !failed)) return;
    detailLoading.value = true;
    try {
      if (space === "demo") {
        const rows = await demoReportRows(props.ticket, ref);
        if (controller.signal.aborted) return;
        demoRows.value = rows;
        failures.value = failureDetails(rows);
      } else {
        const rows = await api(reportPath(id, ref) + "failures", "GET", undefined, controller.signal);
        if (!controller.signal.aborted) failures.value = rows;
      }
    } catch (error) {
      if (!controller.signal.aborted) detailError.value = (error as Error).message;
    } finally {
      if (!controller.signal.aborted) detailLoading.value = false;
    }
  }, { immediate: true },
);

async function locateFailure() {
  await nextTick();
  failureSection.value?.focus({ preventScroll: true });
  failureSection.value?.scrollIntoView({ block: "center" });
}

function fileUrl(kind: FileKind, download = false) {
  return reportFileUrl(props.ticket.id, batch.value, kind, download);
}


function download(kind: FileKind) {
  const link = document.createElement("a");
  if (props.space === "team") {
    link.href = fileUrl(kind, true);
    link.click();
    return;
  }
  const chosen = report.value;
  if (!chosen) return;
  const data = kind === "html" ? demoReportHtml(props.ticket, chosen, demoRows.value) : JSON.stringify({
    demo: true, id: props.ticket.id, batch: batch.value, counts: chosen.counts, acceptance: chosen.acceptance, defects: chosen.defects,
    cases: demoRows.value.map(({ definition, outcome }) => ({ title: definition?.["用例标题"], ...outcome })),
  }, null, 2);
  const url = URL.createObjectURL(new Blob([data], { type: fileTypes[kind][2] + ";charset=utf-8" }));
  link.href = url;
  link.download = [formatId(props.ticket.id), batch.value, "示例", fileTypes[kind][0]].join("-");
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
</script>

<template>
  <section class="ticket-card report-page">
    <div class="ticket-card-head report-head">
      <h2>{{ overall ? '总体测试报告' : '执行批次报告' }}</h2>
      <label v-if="reports.length">
        报告范围
        <select v-model="batch">
          <option v-for="r in reports" :key="r.ref" :value="r.ref">
            {{ r.label }}{{ r.ref !== overallRef && r.finished ? ' · ' + date.format(r.finished) : '' }}
          </option>
        </select>
      </label>
    </div>
    <p v-if="listError" role="alert">{{ listError }}</p>
    <p v-else-if="listLoading && !report" class="muted" role="status">正在读取测试报告…</p>
    <p v-else-if="!report" class="muted">本次提测尚无执行报告。</p>
    <template v-if="report">
      <div class="report-meta">
        <template v-if="overall">
          <TicketStatusBadge :ticket="reportTicket" />
          <small v-if="report.updated" class="muted">更新于 {{ date.format(report.updated) }}</small>
        </template>
        <template v-else>
          <small class="muted">本批次结论</small>
          <span class="badge" :class="report.status"><i />{{ states[report.status] }}</span>
        </template>
        <code v-if="report.runId">{{ report.runId }}</code>
      </div>
      <div v-if="counts.length" class="report-counts">
        <template v-for="[label, value] in counts" :key="label">
          <button v-if="label === '未通过' && value > 0 && report.reportReady !== false" type="button" class="failure-count"
            :aria-label="'查看 ' + value + ' 条未通过用例'" @click="locateFailure">
            <strong>{{ value }}</strong><span>未通过 ›</span>
          </button>
          <div v-else><strong>{{ value }}</strong><span>{{ label }}</span></div>
        </template>
      </div>
      <p v-if="report.note" class="result-note">{{ report.note }}</p>
      <a v-if="space === 'team' && report.manualPassed" class="text-btn original-report-link" :href="fileUrl('html') + '?original=true'"
        target="_blank" rel="noopener noreferrer">查看原始执行报告</a>
      <div class="file-list">
        <div v-for="kind in report.files" :key="kind">
          <span class="file-icon"><FileText :size="19" /></span>
          <div><b>{{ kind === 'xlsx' && report.manualPassed ? '原始用例 Excel' : fileTypes[kind][1] }}</b><small>{{ fileTypes[kind][0] }}</small></div>
          <button v-if="kind === 'html'" class="btn small" type="button"
            :disabled="space === 'demo' && detailLoading" @click="preview = true">
            <Eye :size="16" />预览
          </button>
          <button class="icon-btn" type="button" :aria-label="'下载' + fileTypes[kind][1]"
            :disabled="space === 'demo' && detailLoading" @click="download(kind)">
            <Download :size="17" />
          </button>
        </div>
      </div>
      <section v-if="report.counts?.failed && report.reportReady !== false" ref="failureSection" class="report-failures" tabindex="-1" aria-label="未通过用例明细">
        <h3>未通过用例</h3>
        <p v-if="detailLoading" role="status">正在读取未通过用例…</p>
        <p v-else-if="detailError" role="alert">{{ detailError }}</p>
        <p v-else-if="!failures.length">当前报告没有可展示的逐条失败明细。</p>
        <article v-for="f in failures" :key="f.case_id">
          <b>{{ f.case_id }} · {{ f.title || '未通过用例' }}</b>
          <dl><dt>复现步骤</dt><dd>{{ f.steps || '本批次未记录' }}</dd>
            <dt>预期结果</dt><dd>{{ f.expected || '本批次未记录' }}</dd>
            <dt>实际结果</dt><dd>{{ f.actual || '本批次未记录' }}</dd>
            <dt>证据</dt><dd>{{ f.evidence || '本批次未留存' }}
              <a v-if="space === 'team' && report.files.includes('zip')" :href="fileUrl('zip', true)">下载本批次证据包</a></dd>
          </dl>
        </article>
      </section>
      <BatchReportPreview v-if="preview" :ticket="ticket" :space="space" :report="report" :demo-rows="demoRows" @close="preview = false" />
    </template>
  </section>
  <slot v-if="report && !overall" :batch="report.ref" />
</template>

<style scoped>
.report-head { flex-wrap: wrap; gap: 12px; }
.report-head label { display: flex; align-items: center; gap: 8px; font-size: 14px; }
.report-head select { min-width: 0; max-width: 100%; }
.report-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 9px; margin: 12px 0; }
.report-meta code { overflow-wrap: anywhere; }
.result-note { margin: 0; }
.original-report-link { display:inline-block; margin:8px 0; }
.failure-count { background: #fff1f2; border: 1px solid #efc9d1; border-radius: 8px; color: #922840; cursor: pointer; text-align: left; padding: 12px; }
.failure-count strong, .failure-count span { display: block; }
.report-failures { margin: 20px 0 0; scroll-margin-top: 72px; }
.report-failures article { margin-top: 8px; padding: 14px; border: 1px solid var(--line); border-radius: 8px; }
.report-failures dl { display: grid; grid-template-columns: 5em minmax(0, 1fr); gap: 8px; font-size: 14px; }
.report-failures dt { color: var(--muted); }
.report-failures dd { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.report-failures a { display: block; }
</style>
