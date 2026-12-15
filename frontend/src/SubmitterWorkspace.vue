<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { ArrowLeft, CircleAlert, Plus, X } from "lucide-vue-next";
import TicketDetails from "./TicketDetails.vue";
import TicketChatDrawer from "./TicketChatDrawer.vue";
import TicketForm from "./TicketForm.vue";
import { deleteServerDraft, migrateTicketDraft, ticketDraftKey, type DraftRow, type DraftSubmission } from "./ticketDraft";
import TicketList from "./TicketList.vue";
import { emptyCatalog, type Catalog } from "./catalog";
import { type Upload } from "./materials";
import { createUuid } from "./uuid";
import { api } from "./api";
import type { User } from "./access";
import { blank, formatId, ticketSections, ticketSubmission, type Fields, type RepositoryUpdate, type TicketFilter, type Ticket, type TicketRow, type TicketSection } from "./tickets";

const props = defineProps<{ user: User }>();
const listAllowed = computed(() => props.user.menus?.includes("my-tickets"));
const inboxAllowed = computed(() => props.user.menus?.includes("notifications"));
const returnLink = computed(() => listAllowed.value ? "#team/my-tickets" : "#team/notifications");
const displayName = computed(() => props.user.displayName || props.user.username);
const emit = defineEmits<{ unread: [count: number] }>();
type Notice = { id: number; ticketId: number; pending: number; created: number; readAt: number | null; title: string;
  kind: "questions" | "preflight" | "data" | "budget"; state: "manual" | "failed" | "resolved" | "pending" | "approved" | "deferred" | "finished" | null };
const noticeActions = {questions: "查看需求答疑", preflight: "查看执行前检查", data: "查看测试数据准备", budget: "查看创建计划"};
const notifications = ref<Notice[]>([]);
const tickets = ref<TicketRow[]>([]);
const drafts = ref<DraftRow[]>([]);
const chatTicket = ref<TicketRow | null>(null);
const selected = ref<Ticket>();
const selectedId = ref(0);
const section = ref<TicketSection>("details");
const reportRef = ref<string>();
const catalog = emptyCatalog();
const revisions = ref<Record<string, string>>({});
const pageSize = 10;
const page = ref(1);
const total = ref(0);
const pages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));
const search = ref("");
const searchTerm = ref("");
const filter = ref<TicketFilter>("all");
const tab = ref<"tickets" | "messages">("tickets");
const listHref = computed(() => tab.value === "messages" && inboxAllowed.value ? "#team/notifications" : returnLink.value);
const ticketHref = computed(() => `${listHref.value}/${selectedId.value}`);
const backLabel = computed(() => listHref.value === "#team/my-tickets" ? "我的提测" : "消息通知");
const loading = ref(false);
const error = ref("");
const submissionCatalog = ref<Catalog>();
const formOpen = ref(false);
const showList = computed(() => listAllowed.value && tab.value === "tickets" && !selectedId.value && !formOpen.value);
const receipt = ref("");
const message = ref("");
let messageTimer = 0;
let submissionKey = "";
const newPath = "#team/my-tickets/new";
const draftPath = newPath + "/draft";
const resumeDraft = ref(false);
const selectedDraftId = ref<string>();
const submissionDraftKey = computed(() => ticketDraftKey("team", props.user));
const newFields = computed(() => ({ ...blank, owner: displayName.value }));

function closeMessage() {
  window.clearTimeout(messageTimer);
  message.value = "";
}
function showMessage(errorText: string) {
  closeMessage();
  message.value = errorText;
  messageTimer = window.setTimeout(closeMessage, 5000);
}
async function loadSubmissionOptions() {
  const query = ++request;
  loading.value = true;
  error.value = "";
  submissionCatalog.value = undefined;
  try {
    const options = await api("submitter/submission-options");
    if (query === request) submissionCatalog.value = options;
  } catch (e) { if (query === request) error.value = (e as Error).message; }
  finally { if (query === request) loading.value = false; }
}
function openSubmission() {
  location.hash = newPath;
}
function closeSubmission() {
  location.hash = "#team/my-tickets";
}
async function submitOwn(fields: Fields, uploads: Upload[], draft?: DraftSubmission) {
  const { ticket } = await api("submitter/tickets", "POST", ticketSubmission(submissionKey, fields, uploads, draft));
  receipt.value = formatId(ticket.id) + " 已提交，等待执行器领取。";
  search.value = searchTerm.value = "";
  filter.value = "all";
  page.value = 1;
  location.hash = "#team/my-tickets";
}
function draftHref(draft: DraftRow) {
  return draftPath + "/" + draft.id;
}
function rememberDraftUrl(id: string) {
  history.replaceState(null, "", draftPath + "/" + id);
}

const date = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Shanghai" });
let timer = 0;
let request = 0;

async function loadInbox() {
  if (!inboxAllowed.value) return;
  try {
    const data = await api("submitter/notifications");
    notifications.value = data.items;
    emit("unread", data.unread);
  } catch (e) { if (tab.value === "messages") error.value = (e as Error).message; }
}
async function loadTickets(quiet = false, requestedPage = page.value) {
  if (!showList.value) return;
  const query = ++request;
  loading.value = !quiet;
  const params = new URLSearchParams({ page: String(requestedPage), size: String(pageSize), include_progress: "true", include_drafts: "true" });
  if (searchTerm.value) params.set("q", searchTerm.value);
  if (filter.value !== "all") params.set("status", filter.value);
  try {
    await migrateTicketDraft(submissionDraftKey.value).catch(() => {});
    if (query !== request) return;
    const data = await api("submitter/tickets?" + params);
    if (query !== request) return;
    tickets.value = data.items;
    drafts.value = data.drafts ?? [];
    total.value = data.total;
    page.value = data.page;
    error.value = "";
  } catch (e) { if (query === request) error.value = (e as Error).message; }
  finally { if (query === request) loading.value = false; }
}
function changePage(next: number) {
  void loadTickets(false, next);
}
watch(search, (value, _, cleanup) => {
  const delay = window.setTimeout(() => { searchTerm.value = value.trim(); }, 200);
  cleanup(() => window.clearTimeout(delay));
});
watch([searchTerm, filter], () => changePage(1));

async function syncLocation() {
  chatTicket.value = null;
  const hash = location.hash;
  const match = /^#team\/(?:my-tickets|notifications)\/([1-9][0-9]{0,15})(?:\/([^/]+)(?:\/([^/]+))?)?$/.exec(hash);
  const id = match?.[1];
  const draftMatch = /^#team\/my-tickets\/new\/draft(?:\/([a-f0-9-]{36}))?$/i.exec(hash);
  const nextForm = Boolean(listAllowed.value && (hash === newPath || draftMatch));
  resumeDraft.value = nextForm && Boolean(draftMatch);
  selectedDraftId.value = nextForm ? draftMatch?.[1] : undefined;
  tab.value = hash.startsWith("#team/notifications") ? "messages" : "tickets";
  const nextId = Number(id) || 0;
  if (nextId !== selectedId.value) selected.value = undefined;
  selectedId.value = nextId;
  const requested = match?.[2];
  section.value = !listAllowed.value ? "questions"
    : requested && requested !== "ai" && Object.hasOwn(ticketSections, requested) ? requested as TicketSection
    : tab.value === "messages" ? "questions" : "details";
  reportRef.value = undefined;
  if (section.value === "report" && match?.[3]) {
    try { reportRef.value = decodeURIComponent(match[3]); } catch {}
  }
  error.value = "";
  request++;
  if (nextForm) {
    if (!formOpen.value) submissionKey = createUuid();
    formOpen.value = true;
    receipt.value = "";
    await loadSubmissionOptions();
    return;
  }
  formOpen.value = false;
  submissionKey = "";
  closeMessage();
  if (tab.value === "messages" && !id) {
    loading.value = false;
    await loadInbox();
    return;
  }
  if (!id) {
    await loadTickets();
    return;
  }
  await refreshSelected();
}
async function refreshSelected() {
  const id = selectedId.value;
  if (!id) return;
  const query = ++request;
  if (!selected.value) loading.value = true;
  try {
    const ticket = await api((listAllowed.value ? "tickets/" : "submitter/tickets/") + id);
    if (query === request) {
      selected.value = ticket;
      error.value = "";
    }
  } catch (e) {
    if (query === request) {
      selected.value = undefined;
      error.value = (e as Error).message;
    }
  }
  finally { if (query === request) loading.value = false; }
}
function repositorySaved({ ticketId, gitRepo, gitRef }: RepositoryUpdate) {
  if (selected.value?.id === ticketId) selected.value = { ...selected.value, gitRepo, gitRef };
}
function refreshTicketAndInbox() {
  void refreshSelected();
  void loadInbox();
}
async function openNotice(notice: Notice) {
  if (!notice.readAt) {
    try {
      await api("submitter/notifications/" + notice.id + "/read?kind=" + notice.kind, "POST");
      await loadInbox();
    } catch (e) { error.value = (e as Error).message; }
  }
  location.hash = "#team/notifications/" + notice.ticketId + (notice.kind === "questions" ? "/questions" : "/details");
}
function noticeLabel(notice: Notice) {
  if (notice.kind === "budget") return notice.state === "pending" ? "数据创建计划等待确认" : "数据创建计划状态已更新";
  if (notice.kind === "data") return notice.pending ? `测试数据准备 · ${notice.pending} 条待补充` : "待补充的测试数据已就绪";
  if (notice.kind === "preflight") {
    if (notice.state === "resolved") return "执行前检查已处理";
    return notice.state === "manual" ? "执行前检查 · 待人工核验环境" : "执行前检查未通过";
  }
  return notice.pending ? "需求答疑已更新 · " + notice.pending + " 项待确认" : "需求答疑已确认";
}
onMounted(() => {
  window.addEventListener("hashchange", syncLocation);
  void syncLocation();
  if (location.hash !== "#team/notifications") void loadInbox();
  timer = window.setInterval(() => {
    if (document.hidden) return;
    void loadInbox();
    if (selectedId.value && section.value === "questions" && !selected.value?.reviewPreflight && !location.hash.endsWith("/details")) return;
    if (selected.value) {
      const revision = String(Date.now());
      revisions.value = { questions: revision, cases: revision, runs: revision, activity: revision };
      void refreshSelected();
    }
    else if (showList.value && !loading.value) void loadTickets(true);
  }, 15000);
});
onBeforeUnmount(() => {
  request++;
  window.removeEventListener("hashchange", syncLocation);
  window.clearInterval(timer);
  window.clearTimeout(messageTimer);
});
</script>

<template>
  <div class="submitter-workspace">
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <template v-if="formOpen">
      <TicketForm v-if="submissionCatalog" :key="submissionDraftKey + '/' + resumeDraft + '/' + selectedDraftId" space="team" submitter :initial="newFields"
        :catalog="submissionCatalog" :draft-key="submissionDraftKey" :resume-draft="resumeDraft" :draft-id="selectedDraftId" :agent-options="null" :save="submitOwn"
        @draft-saved="rememberDraftUrl" @close="closeSubmission" @validation-error="showMessage" />
      <p v-else-if="loading" class="muted" role="status">正在读取提测选项…</p>
      <div v-else class="case-toolbar">
        <a class="btn small" href="#team/my-tickets">返回我的提测</a>
        <button class="btn small" type="button" @click="loadSubmissionOptions">重新加载</button>
      </div>
    </template>
    <TicketDetails v-else-if="selected" :key="selected.id" :ticket="selected" :catalog="catalog" space="team"
      :section="section" :report-ref="reportRef" :revisions="revisions"
      :personal="{ listHref, backLabel, ticketHref, questionsOnly: !listAllowed, fromInbox: tab === 'messages' }"
      @refresh-ticket="refreshTicketAndInbox" @repository-saved="repositorySaved" />
    <section v-else-if="selectedId" class="panel empty">
      <p v-if="loading" role="status">正在读取提测单…</p>
      <a v-else class="btn small" :href="listHref"><ArrowLeft :size="15" />返回{{ backLabel }}</a>
    </section>
    <section v-else-if="tab === 'messages' && inboxAllowed" class="ticket-card">
      <div class="ticket-card-head"><h1>消息通知</h1><button class="btn small" type="button" @click="loadInbox">刷新</button></div>
      <p v-if="!notifications.length" class="muted">暂无消息。</p>
      <div v-for="notice in notifications" :key="notice.kind + '/' + notice.id" class="submitter-row">
        <div>
          <strong>{{ formatId(notice.ticketId) }} · {{ notice.title }}</strong>
          <span v-if="!notice.readAt" class="badge failed">未读</span>
          <p>{{ noticeLabel(notice) }} · {{ date.format(notice.created) }}</p>
        </div>
        <button class="btn small" type="button" @click="openNotice(notice)">{{ noticeActions[notice.kind] }}</button>
      </div>
    </section>
    <template v-else-if="showList">
      <div class="page-head">
        <div>
          <h1>我的提测</h1>
          <p>查看提测单的当前状态、执行结果和需求答疑。</p>
        </div>
        <div class="ticket-actions">
          <a class="btn primary" :href="newPath"><Plus :size="17" aria-hidden="true" />新建提测</a>
        </div>
      </div>
      <p v-if="receipt" class="submitter-receipt" role="status">{{ receipt }}</p>
      <TicketList v-model:search="search" v-model:filter="filter" :rows="tickets" :total="total"
        :drafts="drafts" :draft-href="draftHref" :remove-draft="deleteServerDraft"
        :page="page" :pages="pages" :loading="loading" list-href="#team/my-tickets"
        @refresh="loadTickets()" @create="openSubmission" @page-change="changePage">
        <template #actions="{ ticket }">
          <a class="text-btn" :href="`#team/my-tickets/${ticket.id}`" @click.stop>查看详情</a>
          <a class="text-btn" :href="`#team/my-tickets/${ticket.id}/questions`" @click.stop>需求答疑</a>
          <button type="button" class="text-btn" aria-haspopup="dialog"
            :aria-label="'唤起小测 ' + ticket.title" @click.stop="chatTicket = ticket">唤起小测</button>
        </template>
      </TicketList>
    </template>
    <section v-else-if="!inboxAllowed" class="ticket-card">
      <p class="muted">当前角色暂无可用菜单。</p>
    </section>
    <TicketChatDrawer v-if="showList && chatTicket" :key="chatTicket.id" space="team"
      :ticket="chatTicket" personal @close="chatTicket = null" />
    <div v-if="message" class="toast toast-error" role="alert">
      <CircleAlert :size="18" aria-hidden="true" /><span>{{ message }}</span>
      <button type="button" class="icon-btn" aria-label="关闭提示" @click="closeMessage"><X :size="16" aria-hidden="true" /></button>
    </div>
  </div>
</template>

<style scoped>
.submitter-row { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; border-top:1px solid var(--line); padding:14px 0; }
.submitter-row .badge { margin-left:8px; }
.submitter-row p { margin:6px 0 0; color:var(--muted); font-size:14px; }
.submitter-receipt { padding: 10px 12px; background: #eaf5ef; color: #27674d; border-radius: 8px; }
</style>
