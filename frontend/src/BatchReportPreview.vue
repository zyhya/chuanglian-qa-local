<script setup lang="ts">
import { computed, ref, watch } from "vue";
import Modal from "./Modal.vue";
import { demoReportHtml, overallRef, reportFileUrl, type BatchReport } from "./executionReports";
import { sourceReport, type ReportRow } from "./quality";
import type { Space, Ticket } from "./tickets";

const props = defineProps<{ ticket: Ticket; space: Space; report: BatchReport; demoRows?: ReportRow[] }>();
defineEmits<{ close: [] }>();
const rows = ref<ReportRow[]>();
const error = ref("");
watch(() => [props.space, props.ticket.id, props.report.ref, props.demoRows] as const,
  async ([space, , reportRef, suppliedRows], _, cleanup) => {
    rows.value = suppliedRows;
    error.value = "";
    if (space !== "demo" || suppliedRows) return;
    let active = true;
    cleanup(() => { active = false; });
    try {
      const report = await sourceReport(space, props.ticket, reportRef);
      if (active) rows.value = report.cases;
    } catch (e) {
      if (active) error.value = (e as Error).message;
    }
  }, { immediate: true },
);
const html = computed(() => rows.value && demoReportHtml(props.ticket, props.report, rows.value));
const url = computed(() => {
  if (props.space !== "team") return;
  const path = reportFileUrl(props.ticket.id, props.report.ref, "html");
  return props.report.ref === overallRef && props.report.updated ? path + "?v=" + props.report.updated : path;
});
</script>

<template>
  <Modal class="report-preview" :title="'HTML 报告 · ' + report.label" @close="$emit('close')">
    <p v-if="error" class="preview-message" role="alert">{{ error }}</p>
    <p v-else-if="space === 'demo' && !html" class="preview-message muted" role="status">正在读取测试报告…</p>
    <iframe v-else class="report-frame" title="HTML 报告预览"
      :src="url"
      :srcdoc="space === 'demo' ? html : undefined"
      sandbox="allow-scripts" />
  </Modal>
</template>

<style scoped>
.report-preview { width: min(1120px, calc(100vw - 28px)); }
.report-frame { display: block; width: 100%; height: min(76vh, 710px); height: min(76dvh, 710px); border: 0; }
.preview-message { padding: 14px 22px; }
</style>
