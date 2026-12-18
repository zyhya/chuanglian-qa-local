<script setup lang="ts">
import { computed, ref } from "vue";
import { Activity, ChevronDown, ChevronRight, Inbox, ListFilter, RefreshCw, Search, X } from "lucide-vue-next";
import StageHint from "./StageHint.vue";
import Modal from "./Modal.vue";
import type { DraftRow } from "./ticketDraft";
import TicketStatusBadge from "./TicketStatusBadge.vue";
import { formatId, formatTicketTime, qaProgress, suites, testTypes, ticketStates, type StageSnapshot, type TicketFilter, type TicketRow } from "./tickets";

const props = defineProps<{
  rows: TicketRow[];
  drafts?: DraftRow[];
  draftHref?: (draft: DraftRow) => string;
  removeDraft?: (draft: DraftRow) => Promise<unknown>;
  total: number;
  page: number;
  pages: number;
  loading: boolean;
  recent?: boolean;
  listHref?: string;
  createDisabled?: boolean;
  snapshot?: (ticket: TicketRow) => StageSnapshot;
}>();
const search = defineModel<string>("search", { required: true });
const filter = defineModel<TicketFilter>("filter", { required: true });
const emit = defineEmits<{ refresh: []; create: []; pageChange: [page: number] }>();
const deleting = ref<DraftRow>();
const deletingDraft = ref(false);
const deleteError = ref("");
const titleOfDraft = (row: DraftRow) => row.title.trim() || "未命名提测单";

async function confirmDelete() {
  if (!deleting.value || !props.removeDraft || deletingDraft.value) return;
  deletingDraft.value = true;
  deleteError.value = "";
  try {
    await props.removeDraft(deleting.value);
    deleting.value = undefined;
    emit("refresh");
  } catch (error) {
    deleteError.value = (error as Error).message;
  } finally {
    deletingDraft.value = false;
  }
}

function tint(value: string) {
  const colors = ["violet", "blue", "orange", "mint", "rose"];
  const sum = Array.from(value).reduce((total, character) => total + character.charCodeAt(0), 0);
  return colors[sum % colors.length];
}
function link(id: number, questions = false) {
  return props.listHref ? `${props.listHref}/${id}${questions ? "/questions" : ""}` : undefined;
}
function openTicket(id: number) {
  const href = link(id);
  if (href) location.hash = href;
}
const supplementLabels = {
  queued: "用例待补齐",
  running: "用例补齐中",
  passed: "用例已补齐",
  failed: "用例补齐未完成",
  blocked: "用例补齐受阻",
};
function progressFor(ticket: TicketRow): StageSnapshot {
  const current = props.snapshot?.(ticket) ?? ticket.progress;
  const supplement = ticket.designSupplementStatus;
  if (supplement && (supplement === "queued" || supplement === "running" || (ticket.status !== "queued" && ticket.status !== "running"))) {
    const stage = supplementLabels[supplement];
    if (supplement === "running" && current && ticket.progress) {
      return {...current, stage};
    }
    return {stage, detail: supplement === "passed" ? "已完成全量用例设计和评审。"
      : supplement === "queued" ? "已排队，等待执行器补充剩余用例。"
      : supplement === "running" ? "正在补充和评审剩余用例。"
      : "请在提测详情查看原因，或继续最近批次。"};
  }
  return current ?? {
    stage: "暂无步骤记录", detail: "尚未取得本轮的步骤记录。",
  };
}
const progressById = computed(() =>
  Object.fromEntries(props.rows.map(ticket => [ticket.id, progressFor(ticket)]))
);
function typeLabel(kind: TicketRow["kind"]) {
  return kind === "mixed" ? "页面 + 接口" : kind ? testTypes[kind] : "未记录";
}
function clearFilters() {
  search.value = "";
  filter.value = "all";
}
function actuallyRunning(ticket: TicketRow) {
  return ticket.status === "running" && ticket.reviewPreflightState !== "awaiting_start";
}
</script>

<template>
  <section class="panel table-panel">
    <slot name="heading" />
    <div class="table-tools" :class="{ 'list-toolbar': !recent }">
      <div class="search">
        <Search :size="16" aria-hidden="true" />
        <input v-model="search" maxlength="256" placeholder="搜索提测单、项目或提测人" aria-label="搜索提测单" />
        <button v-if="search" type="button" class="clear-search" aria-label="清除搜索" @click="search = ''">
          <X :size="14" aria-hidden="true" />
        </button>
      </div>
      <label class="filter">
        <ListFilter :size="15" aria-hidden="true" />
        <select v-model="filter" aria-label="筛选执行状态">
          <option value="all">全部状态</option>
          <option v-if="drafts" value="draft">草稿</option>
          <option v-for="(label, status) in ticketStates" :key="status" :value="status">{{ label }}</option>
        </select>
        <ChevronDown :size="14" aria-hidden="true" />
      </label>
      <div v-if="!recent" class="list-actions">
        <span class="count-info">{{ total }} 条记录</span>
        <button class="btn small" type="button" :disabled="loading" @click="emit('refresh')">
          <RefreshCw :size="14" aria-hidden="true" />刷新列表
        </button>
      </div>
    </div>
    <div v-if="loading && !rows.length && !drafts?.length" class="empty" role="status">
      <Activity :size="22" aria-hidden="true" />正在读取工作区…
    </div>
    <div v-else-if="!rows.length && !drafts?.length" class="empty">
      <span><Inbox :size="26" aria-hidden="true" /></span>
      <h3>{{ search || filter !== 'all' ? '没有匹配的提测单' : '暂无提测记录' }}</h3>
      <button v-if="search || filter !== 'all'" class="btn small" type="button" @click="clearFilters">清除筛选</button>
      <button v-else-if="listHref" class="btn small" type="button" :disabled="createDisabled" @click="emit('create')">新建提测</button>
    </div>
    <div v-else class="table-scroll">
      <table :class="{ 'recent-tickets': recent }">
        <thead>
          <tr>
            <th scope="col">提测单</th>
            <th scope="col">所属项目</th>
            <th v-if="!recent" scope="col">执行器</th>
            <th v-if="!recent" scope="col">测试类型</th>
            <th v-if="!recent" scope="col">测试范围</th>
            <th scope="col">状态</th>
            <th v-if="!recent" scope="col">执行进度</th>
            <th scope="col" class="ticket-owner-col">提测人</th>
            <th scope="col">提交时间</th>
            <th scope="col" :class="{ 'retry-cell': !recent }">{{ recent ? "" : "操作" }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="draft in drafts" :key="'draft/' + draft.id" class="draft-row">
            <td class="ticket-main-cell">
              <a class="ticket-name" :href="draftHref?.(draft)">
                <b>{{ titleOfDraft(draft) }}</b><small>{{ draft.version || "版本待填写" }}</small>
              </a>
            </td>
            <td class="ticket-project-cell">{{ draft.project || "未选择" }}</td>
            <td v-if="!recent" class="ticket-executor-cell"><span class="mobile-field-label">执行器</span><span>—</span></td>
            <td v-if="!recent" class="ticket-type-cell"><span class="mobile-field-label">测试类型</span><span>{{ typeLabel(draft.kind || null) }}</span></td>
            <td v-if="!recent" class="ticket-suite-cell"><span class="mobile-field-label">测试范围</span><span>{{ suites[draft.suite] }}</span></td>
            <td class="ticket-status-cell"><span class="badge draft-badge"><i />草稿</span></td>
            <td v-if="!recent" class="ticket-stage-cell"><span class="mobile-field-label">执行进度</span><span>—</span></td>
            <td class="ticket-owner-col">{{ draft.owner || "—" }}</td>
            <td class="ticket-time-cell"><time :title="'草稿保存于 ' + formatTicketTime(draft.savedAt)">保存于 {{ formatTicketTime(draft.savedAt) }}</time></td>
            <td class="ticket-action-cell retry-cell">
              <div class="ticket-actions">
                <a class="text-btn" :href="draftHref?.(draft)" :aria-label="'编辑草稿 ' + titleOfDraft(draft)">编辑</a>
                <button v-if="removeDraft" type="button" class="text-btn danger" :aria-label="'删除草稿 ' + titleOfDraft(draft)"
                  @click="deleting = draft; deleteError = ''">删除</button>
              </div>
            </td>
          </tr>
          <tr v-for="ticket in rows" :key="ticket.id" @click="openTicket(ticket.id)">
            <td class="ticket-main-cell">
              <component :is="listHref ? 'a' : 'span'" class="ticket-name" :href="link(ticket.id)" @click.stop>
                <b>{{ ticket.title }}</b><small><code>{{ formatId(ticket.id) }}</code><span>·</span>{{ ticket.version }}</small>
              </component>
              <small v-if="!recent" class="submission-origin">
                <a v-if="ticket.sourceTicketId && listHref" :href="link(ticket.sourceTicketId)" @click.stop>用例回归 · 来源 {{formatId(ticket.sourceTicketId)}}</a>
                <template v-else>{{ticket.sourceTicketId ? '用例回归' : '新需求测试'}}</template>
              </small>
            </td>
            <td class="ticket-project-cell">
              <span class="project-chip"><i class="project-dot" :class="tint(ticket.project)" />{{ ticket.project }}</span>
            </td>
            <td v-if="!recent" class="ticket-executor-cell">
              <span class="mobile-field-label">执行器</span><span>{{ ticket.agentName || "未记录" }}</span>
            </td>
            <td v-if="!recent" class="ticket-type-cell">
              <span class="mobile-field-label">测试类型</span>
              <span>{{ typeLabel(ticket.kind) }}<small v-if="ticket.kind === 'mixed'" class="historical-kind">（历史）</small></span>
            </td>
            <td v-if="!recent" class="ticket-suite-cell">
              <span class="mobile-field-label">测试范围</span><span>{{ ticket.suite ? suites[ticket.suite] : "未记录" }}</span>
            </td>
            <td class="ticket-status-cell">
              <TicketStatusBadge :ticket="ticket" :progress="progressById[ticket.id]" :qa-href="recent ? link(ticket.id, true) : undefined" />
              <small v-if="ticket.smokeOutcome && recent && ticket.designSupplementStatus" class="supplement-status">
                {{ supplementLabels[ticket.designSupplementStatus] }}
              </small>
            </td>
            <td v-if="!recent" class="ticket-stage-cell">
              <span class="mobile-field-label">执行进度</span>
              <template v-if="ticket.requirementQa">
                <a v-if="listHref" class="text-btn" :href="link(ticket.id, true)" @click.stop>{{ qaProgress(ticket.requirementQa) }}</a>
                <span v-else>{{ qaProgress(ticket.requirementQa) }}</span>
              </template>
              <div v-else class="ticket-progress">
                <StageHint :snapshot="progressById[ticket.id]" />
                <div v-if="progressById[ticket.id].metric || actuallyRunning(ticket)" class="progress-track">
                  <progress :value="progressById[ticket.id].metric?.completed"
                    :max="progressById[ticket.id].metric?.total ?? 1"
                    :aria-label="progressById[ticket.id].stage"
                    :aria-valuetext="progressById[ticket.id].summary ?? '进行中，待回传总量'" />
                </div>
                <small v-if="progressById[ticket.id].summary">{{ progressById[ticket.id].summary }}</small>
                <small v-else-if="actuallyRunning(ticket) && !progressById[ticket.id].metric">待回传完成量</small>
                <small v-else-if="ticket.dispatch?.reason">{{ [ticket.dispatch.reason, ticket.dispatch.blocker ? formatId(ticket.dispatch.blocker) : undefined].filter(Boolean).join(' · ') }}</small>
              </div>
            </td>
            <td class="ticket-owner-col">
              <span class="owner"><i class="avatar" :class="tint(ticket.owner)">{{ Array.from(ticket.owner)[0] }}</i>{{ ticket.owner }}</span>
            </td>
            <td class="ticket-time-cell"><time>{{ formatTicketTime(ticket.created) }}</time></td>
            <td class="ticket-action-cell" :class="{ 'retry-cell': !recent }">
              <div v-if="!recent" class="ticket-actions"><slot name="actions" :ticket="ticket" /></div>
              <ChevronRight v-else :size="15" aria-hidden="true" />
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="!recent && pages > 1" class="pagination">
      <span>第 {{ page }} / {{ pages }} 页</span>
      <button class="btn small" type="button" :disabled="page === 1 || loading" @click="emit('pageChange', page - 1)">上一页</button>
      <button class="btn small" type="button" :disabled="page === pages || loading" @click="emit('pageChange', page + 1)">下一页</button>
    </div>
    <Modal v-if="deleting" title="删除草稿？" @close="!deletingDraft && (deleting = undefined)">
      <div class="modal-body">
        <p>「{{ titleOfDraft(deleting) }}」及其上传的附件将一起删除。</p>
        <p v-if="deleteError" class="error" role="alert">{{ deleteError }}</p>
      </div>
      <footer class="modal-foot">
        <button type="button" class="btn" :disabled="deletingDraft" @click="deleting = undefined">取消</button>
        <button type="button" class="btn danger" :disabled="deletingDraft" @click="confirmDelete">删除草稿</button>
      </footer>
    </Modal>
  </section>
</template>

<style scoped>
.supplement-status { display: block; margin-top: 4px; color: var(--secondary); }
.draft-badge { background: var(--ground); color: var(--secondary); }
.draft-row .ticket-actions { flex-wrap: wrap; }
.ticket-type-cell { max-width: 11ch; white-space: normal; }
.historical-kind { white-space: nowrap; color: var(--secondary); font-size: 12px; }
.ticket-progress { flex: 1; min-width: 0; }
.progress-track { margin: 5px 0 4px; max-width: 28ch; }
.progress-track progress {
  display: block; width: 100%; height: 6px; overflow: hidden;
  border: 0; border-radius: 999px; accent-color: var(--accent); background: #e4e8f2; appearance: none;
}
.progress-track progress::-webkit-progress-bar { background: #e4e8f2; border-radius: inherit; }
.progress-track progress::-webkit-progress-value { background: var(--accent); border-radius: inherit; }
.progress-track progress::-moz-progress-bar { background: var(--accent); border-radius: inherit; }
.progress-track progress:indeterminate {
  background: linear-gradient(90deg, #e4e8f2 0 40%, var(--accent) 46% 54%, #e4e8f2 60% 100%);
  background-size: 200% 100%; animation: ticket-progress-scan 1.7s linear infinite;
}
.progress-track progress:indeterminate::-webkit-progress-bar { background: transparent; }
.progress-track progress:indeterminate::-moz-progress-bar { background: transparent; }
@keyframes ticket-progress-scan { from { background-position: 110% 0; } to { background-position: -10% 0; } }
@media (prefers-reduced-motion: reduce) {
  .progress-track progress:indeterminate { animation: none; background-position: center; }
}
.ticket-progress small { display: block; max-width: 28ch; color: var(--secondary); white-space: normal; }
</style>
