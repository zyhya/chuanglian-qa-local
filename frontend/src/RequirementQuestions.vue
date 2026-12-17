<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useId, watch } from 'vue';
import { ChevronRight, Clock3, FileText, MessageSquareText, Paperclip, RefreshCw, Send } from 'lucide-vue-next';
import { api } from './api';
import { createUuid as uuid } from './uuid';
import { demoReviewBook, addDemoReply, addDemoTextReply, editDemoTextReply, continueDemoReview, downloadDemoReview } from './demoDossier';
import { downloadDemo } from './materials';
import type { ReviewBook } from './casework';
import type { Space, Ticket, TicketRow } from './tickets';
const props=defineProps<{ticket:Ticket | TicketRow; space:Space; submitter?:boolean}>();
const emit = defineEmits<{ refreshTicket: [] }>();
const demoTicket = computed(() => props.ticket as Ticket);
const book=ref<ReviewBook>(),version=ref<number>(),error=ref(''),notice=ref(''),busy=ref(false),fileInput=ref<HTMLInputElement>();
const reviewSection = ref<HTMLElement>();
const uploadButton = ref<HTMLButtonElement>();
const selectedFile = ref<File>();
const fileError = ref("");
const fileNotice = ref("");
const replyFeedback = ref<{ questionId: string; message: string; error?: boolean }>();
const base=computed(()=>`tickets/${props.ticket.id}/requirement-qa`);
const current=computed(()=>book.value?.reviews.find(r=>r.id===version.value)||book.value?.reviews[0]);
const replying = ref("");
const replyVersion = ref<number>();
const editTarget = ref<{id:string;revision:number}>();
const response = ref("");
let requestId = "";
let lastText = "";
let reviewRequest = "";
const attachments = computed(() => {
  const textIds = new Set(book.value?.textReplies?.map(reply => reply.id));
  return book.value?.replies.filter(reply => !textIds.has(reply.id)) ?? [];
});
const pendingText = computed(() => new Map(
  book.value?.textReplies?.filter(reply => !reply.processed).map(reply => [reply.questionId, reply])
));
const draftCount = computed(() => {
  const questions = new Set(book.value?.reviews[0]?.document.questions.filter(q => q.status !== "answered").map(q => q.id));
  return [...pendingText.value.values()].filter(reply => !reply.submitted && questions.has(reply.questionId)).length;
});
const submittedCount = computed(() => [...pendingText.value.values()].filter(reply => reply.submitted).length);
const pendingFiles = computed(() => attachments.value.filter(file => !file.processed).length);
const pendingReplies = computed(() => draftCount.value + submittedCount.value + pendingFiles.value > 0);
const reviewCounts = computed(() => [
  draftCount.value && `${draftCount.value} 条答复未提交`,
  pendingFiles.value && `${pendingFiles.value} 份回复附件待纳入评审`,
  submittedCount.value && `${submittedCount.value} 条答复已提交`,
].filter(Boolean).join(" · "));
const reviewTitle = computed(() => {
  if (book.value?.active) return "本单有任务在处理";
  if (draftCount.value || pendingFiles.value) return "可以提交评审";
  if (submittedCount.value) return "已有答复待评审";
  if (current.value?.document.questions.some(q => q.status !== "answered")) return "等待产品答复";
  return current.value ? "当前没有待提交的答复" : "需求评审";
});
const reviewHint = computed(() => {
  if (book.value?.active) return "本单已排队或正在执行。点击「刷新」查看最新进度。";
  if (replying.value) return "请先保存或取消正在编辑的答复。";
  if (selectedFile.value) return "请先上传所选文件，或取消选择。";
  if (pendingReplies.value) return "提交后锁定本次答复，未答复的问题仍待确认。";
  if (current.value?.document.questions.some(q => q.status !== "answered"))
    return "可在下方逐条回复，或上传一份带问题编号的文件。保存后即可提交评审。";
  return "";
});
const canSubmit = computed(() => book.value && !book.value.active && !busy.value && !replying.value
  && !selectedFile.value && (!props.submitter || pendingReplies.value));
const latest = computed(() => current.value?.id === book.value?.reviews[0]?.id);
function replyLocked(questionId: string) {
  const question = current.value?.document.questions.find(q => q.id === questionId);
  const pending = pendingText.value.get(questionId);
  return !latest.value || !question || question.status === "answered" || !!pending?.submitted;
}
function editorLocked(questionId: string) {
  const pending = pendingText.value.get(questionId);
  return replyLocked(questionId) || editTarget.value?.id !== pending?.id;
}
const expanded = ref(new Set<string>());
const panelId = useId();
function toggleQuestion(id: string) {
  if (expanded.value.has(id)) expanded.value.delete(id);
  else expanded.value.add(id);
}
function switchVersion() {
  expanded.value.clear();
  replyFeedback.value = undefined;
  startReply("");
}
function repliesFor(question: string) {
  return book.value?.textReplies?.filter(r => r.questionId === question && r.versionId <= (current.value?.id ?? 0)) ?? [];
}
function startReply(question: string) {
  if (question && replyLocked(question)) return;
  if (question) replyFeedback.value = undefined;
  replying.value = question;
  if (question) expanded.value.add(question);
  replyVersion.value = question ? current.value?.id : undefined;
  const pending = pendingText.value.get(question);
  editTarget.value = pending ? {id:pending.id, revision:pending.revision} : undefined;
  response.value = pending?.text ?? "";
  requestId = "";
  lastText = "";
}
async function sendReply(questionId: string) {
  const text = response.value.trim();
  if (!text || !replyVersion.value || editorLocked(questionId) || busy.value) return;
  if (!requestId || lastText !== text) requestId = uuid();
  lastText = text;
  busy.value = true;
  replyFeedback.value = undefined;
  try {
    const draft = editTarget.value;
    if (draft) {
      if (props.space === "demo")
        editDemoTextReply(demoTicket.value, draft.id, replyVersion.value, draft.revision, text);
      else
        await api(base.value + "/text-replies/" + draft.id, "PUT",
          { versionId: replyVersion.value, revision: draft.revision, text });
    } else if (props.space === "demo") {
      addDemoTextReply(demoTicket.value, replyVersion.value, questionId, text);
    } else {
      await api(base.value + "/text-replies", "POST", { requestId, versionId: replyVersion.value, questionId, text });
    }
    startReply("");
    replyFeedback.value = { questionId, message: "答复已保存，提交评审前可以继续编辑。" };
    await refreshTicketAndReplies();
  } catch (e) {
    replyFeedback.value = { questionId, message: (e as Error).message, error: true };
    await load();
  }
  finally { busy.value = false; }
}
const counts=computed(()=>{const qs=current.value?.document.questions||[];return `${qs.length} 项问题 · ${qs.filter(q=>q.status!=='answered').length} 项待确认`;});
const labels={pending:'待产品回复',answered:'已确认',clarify:'仍需澄清'};
const fmt=(value:number)=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
const path=(suffix:string)=>'/api/'+base.value+suffix;
async function load() {
  const id = props.ticket.id;
  try {
    const result: ReviewBook = props.space === "demo" ? demoReviewBook(demoTicket.value) : await api(base.value);
    if (id !== props.ticket.id) return;
    const followLatest = version.value === undefined || version.value === book.value?.reviews[0]?.id;
    book.value = result;
    if (replying.value && latest.value && editorLocked(replying.value)) {
      replyFeedback.value = { questionId: replying.value, message: "答复状态已变化，本次未保存的编辑已关闭。", error: true };
      startReply("");
    }
    if (followLatest && !replying.value) version.value = result.reviews[0]?.id;
  } catch (e) {
    if (id === props.ticket.id) error.value = (e as Error).message;
  }
}
async function refreshTicketAndReplies() {
  emit("refreshTicket");
  if (props.space === "demo") await nextTick();
  await load();
}
async function refresh() {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await refreshTicketAndReplies();
  } finally {
    busy.value = false;
  }
}
watch(() => props.ticket.id, () => {
  book.value = undefined;
  reviewRequest = "";
  version.value = undefined;
  error.value = notice.value = "";
  clearFile();
  fileError.value = fileNotice.value = "";
  switchVersion();
  void load();
});
function clearFile() {
  selectedFile.value = undefined;
  if (fileInput.value) fileInput.value.value = "";
}
async function cancelFile() {
  clearFile();
  fileError.value = "";
  await nextTick();
  fileInput.value?.focus();
}
function selectFile() {
  fileError.value = fileNotice.value = "";
  const file = fileInput.value?.files?.[0];
  if (!file) return;
  if (!/\.(docx|pdf|xlsx|md|txt|png|jpe?g)$/i.test(file.name)) {
    fileError.value = "请选择 Word、PDF、Excel、Markdown、TXT 或图片文件。";
  } else if (!file.size || file.size > 10 * 1024 * 1024) {
    fileError.value = "回复文件不能为空，单份最多 10 MB。";
  } else {
    selectedFile.value = file;
    void nextTick(() => uploadButton.value?.focus());
    return;
  }
  clearFile();
}
function goToReview() {
  reviewSection.value?.focus();
}
async function upload() {
  const file = selectedFile.value;
  if (!file || busy.value) return;
  busy.value = true;
  fileError.value = fileNotice.value = "";
  try {
    if (props.space === "demo") {
      await addDemoReply(demoTicket.value, file);
    } else {
      const body = new FormData();
      body.set("submission", JSON.stringify({requestId:uuid(), fields:{}}));
      body.set("requirement", file);
      await api(base.value + "/replies", "POST", body);
    }
    clearFile();
    await refreshTicketAndReplies();
    fileNotice.value = book.value?.active ? "附件已上传，请在当前任务结束后查看评审状态。" : "附件已上传，可随答复一并提交评审。";
  } catch (e) { fileError.value = (e as Error).message; }
  finally { busy.value = false; }
}
async function resume() {
  if (!canSubmit.value) return;
  busy.value = true;
  notice.value = "";
  error.value = "";
  fileNotice.value = "";
  try {
    if (props.space === "demo") {
      continueDemoReview(demoTicket.value);
      version.value = undefined;
      notice.value = "答复已提交，示例评审已排队。";
    } else {
      reviewRequest ||= uuid();
      const run = await api(base.value + "/submit-review", "POST", {requestId: reviewRequest});
      reviewRequest = "";
      notice.value = `已提交评审，第 ${run.number ?? run.id} 批。`;
    }
    replyFeedback.value = undefined;
    await refreshTicketAndReplies();
  } catch (e) {
    error.value = (e as Error).message;
    await load();
  } finally { busy.value = false; }
}
onMounted(load);
</script>
<template>
  <section class="qa-panel">
    <section v-if="book" ref="reviewSection" class="qa-review-action" :class="{ 'qa-review-ready': pendingReplies && !book.active }"
      :aria-labelledby="panelId + '-review-title'" tabindex="-1">
      <span class="qa-review-icon" aria-hidden="true">
        <Clock3 v-if="book.active" :size="20" />
        <MessageSquareText v-else :size="20" />
      </span>
      <div class="qa-review-copy" aria-live="polite">
        <h3 :id="panelId + '-review-title'">{{ reviewTitle }}</h3>
        <p v-if="reviewCounts" class="qa-review-counts">{{ reviewCounts }}</p>
        <p v-if="reviewHint">{{ reviewHint }}</p>
        <p v-if="notice" class="qa-review-notice" role="status">{{ notice }}</p>
      </div>
      <button v-if="!book.active && (pendingReplies || !submitter)"
        :class="['btn qa-review-submit', { primary: pendingReplies }]" type="button"
        :disabled="!canSubmit" @click="resume">
        <Send :size="16" aria-hidden="true" />
        {{ pendingReplies ? '提交答复并继续评审' : '发起需求评审' }}
      </button>
    </section>
    <p v-if="error" class="error" role="alert">{{ error }}</p>

    <section v-if="book" class="qa-attachments" :aria-labelledby="panelId + '-attachments-title'">
      <form class="qa-attachment-form" @submit.prevent="upload">
        <div class="qa-attachment-copy">
          <h3 :id="panelId + '-attachments-title'">回复附件</h3>
          <p :id="panelId + '-file-help'">批量回复请保留问题编号。支持 Word、PDF、Excel、Markdown、TXT 和图片，单份最多 10 MB。</p>
        </div>
        <div v-if="!selectedFile" class="qa-attachment-actions">
          <label class="btn upload-label qa-file-picker" :class="{ 'qa-file-disabled': busy }">
            <Paperclip :size="16" aria-hidden="true" />选择回复文件
            <input ref="fileInput" type="file" accept=".docx,.pdf,.xlsx,.md,.txt,.png,.jpg,.jpeg"
              :aria-describedby="panelId + '-file-help'" :disabled="busy" @change="selectFile" />
          </label>
        </div>
        <div v-if="selectedFile" class="qa-file-selection">
          <span class="qa-file-name"><FileText :size="18" aria-hidden="true" /><span>{{ selectedFile.name }}</span></span>
          <div class="qa-attachment-actions">
            <button class="btn small" type="button" :disabled="busy" @click="cancelFile">取消选择</button>
            <button ref="uploadButton" class="btn small" type="submit" :disabled="busy">上传附件</button>
          </div>
        </div>
      </form>
      <p v-if="fileError" class="error" role="alert">{{ fileError }}</p>
      <p v-if="fileNotice" class="qa-review-notice" role="status">{{ fileNotice }}</p>
      <ul v-if="attachments.length" class="qa-replies" aria-label="已上传的回复附件">
        <li v-for="file in attachments" :key="file.id">
          <FileText :size="18" class="qa-file-icon" aria-hidden="true" />
          <div class="qa-file-info">
            <button v-if="space === 'demo'" type="button" class="text-btn" :title="file.name"
              @click="downloadDemo(file).catch(e => fileError = e.message)">{{ file.name }}</button>
            <a v-else :href="path('/replies/' + file.id)" :title="file.name">{{ file.name }}</a>
            <small>{{ fmt(file.created) }}</small>
          </div>
          <span class="badge" :class="file.processed ? 'passed' : 'blocked'">{{ file.processed ? '已纳入评审' : '待解析' }}</span>
        </li>
      </ul>
    </section>

    <div class="qa-toolbar">
      <div v-if="current" class="qa-version">
        <label class="qa-version-label">
          清单版本
          <select v-model="version" @change="switchVersion">
            <option v-for="r in book?.reviews" :key="r.id" :value="r.id">版本 {{ r.id }} · {{ fmt(r.created) }}</option>
          </select>
        </label>
        <span class="qa-count">{{ counts }}</span>
      </div>
      <div class="qa-tools">
        <template v-if="current">
          <template v-if="space === 'demo'">
            <button class="btn small" type="button" @click="downloadDemoReview(demoTicket, current)">下载文档</button>
            <button class="btn small" type="button" @click="downloadDemoReview(demoTicket, current, true)">下载文档与图片</button>
          </template>
          <template v-else>
            <a class="btn small" :href="path(`/reviews/${current.id}/md`)">下载文档</a>
            <a class="btn small" :href="path(`/reviews/${current.id}/zip`)">下载文档与图片</a>
            <a v-if="current.hasWord" class="btn small" :href="path(`/reviews/${current.id}/docx`)">下载 Word</a>
          </template>
        </template>
        <button type="button" class="btn small" :disabled="busy" @click="refresh"><RefreshCw :size="14" aria-hidden="true" />刷新</button>
      </div>
    </div>

    <template v-if="current">
      <details v-if="current.document.summary" class="qa-summary">
        <summary>评审摘要</summary>
        <p>{{ current.document.summary }}</p>
      </details>
      <p v-if="!current.document.questions.length" class="muted">本版本没有待确认问题。</p>
      <div v-else class="qa-list" aria-label="答疑问题">
        <article v-for="(q, index) in current.document.questions" :key="q.id" class="qa-question">
          <div class="qa-question-header">
            <h4>
              <button type="button" class="qa-title" :aria-expanded="expanded.has(q.id)"
                :aria-controls="panelId + '-details-' + index" @click="toggleQuestion(q.id)">
                <ChevronRight :size="16" aria-hidden="true" /><span>{{ q.id }} · {{ q.title }}</span>
              </button>
            </h4>
            <div class="qa-question-actions">
              <span class="badge" :class="q.status === 'answered' ? 'passed' : 'blocked'">
                {{ latest && q.status !== 'answered' && pendingText.has(q.id)
                  ? (pendingText.get(q.id)?.submitted ? '已提交，待评审' : '已保存，未提交') : labels[q.status] }}
              </span>
              <button v-if="latest && replying !== q.id" class="btn small" type="button"
                :disabled="busy || replyLocked(q.id)"
                :aria-label="(pendingText.has(q.id) && !replyLocked(q.id) ? '编辑答复 ' : '回复 ') + q.id"
                @click="startReply(q.id)">{{ pendingText.has(q.id) && !replyLocked(q.id) ? "编辑答复" : "回复" }}</button>
            </div>
          </div>
          <p v-if="!expanded.has(q.id)" class="qa-ask">
            <span>{{ q.decision ? "确认口径" : "请产品确认" }}</span>{{ q.decision || q.ask }}
          </p>
          <div v-show="expanded.has(q.id)" :id="panelId + '-details-' + index" class="qa-details">
            <dl>
              <dt>请产品确认</dt><dd>{{ q.ask }}</dd>
              <dt>出处</dt><dd>{{ q.source }}</dd>
              <dt>疑问 / 冲突</dt><dd>{{ q.description }}</dd>
              <dt>影响范围</dt><dd>{{ q.impact }}</dd>
              <template v-if="q.decision">
                <dt>确认口径</dt><dd>{{ q.decision }}</dd>
                <dt>答复依据</dt><dd>{{ q.answer_ref }}</dd>
              </template>
            </dl>
            <div v-for="reply in repliesFor(q.id)" :key="reply.id" class="qa-text-reply">
              <strong>{{ reply.author }}</strong>
              <small>{{ fmt(reply.created) }} · {{ reply.processed ? '已纳入评审' : reply.submitted ? '已提交评审' : '未提交' }}</small>
              <p>{{ reply.text }}</p>
            </div>
            <template v-if="expanded.has(q.id)">
              <a v-for="i in q.evidence_indexes" :key="i" :href="path(`/reviews/${current.id}/evidence/${i}`)"
                target="_blank" rel="noreferrer"><img class="qa-evidence" :src="path(`/reviews/${current.id}/evidence/${i}`)"
                :alt="q.id + ' 需求证据 ' + (i + 1)" loading="lazy" /></a>
            </template>
          </div>
          <form v-if="replying === q.id && current.id === replyVersion" class="qa-inline-reply" @submit.prevent="sendReply(q.id)">
            <label class="field">答复 {{ q.id }}
              <textarea v-model="response" required maxlength="8000" rows="4" :readonly="editorLocked(q.id)" placeholder="填写产品口径或补充说明" />
            </label>
            <p v-if="!latest" class="field-help">已有更新的答疑清单。请保存草稿内容，再切换到最新版本回复。</p>
            <div class="qa-tools">
              <button class="btn small" type="button" :disabled="busy" @click="startReply('')">取消</button>
              <button class="btn primary small" :disabled="busy || editorLocked(q.id) || !response.trim()">保存答复</button>
            </div>
          </form>
          <div v-if="replyFeedback?.questionId === q.id" class="qa-inline-feedback">
            <p v-if="replyFeedback.error" class="error" role="alert">{{ replyFeedback.message }}</p>
            <template v-else>
              <p class="qa-review-notice" role="status">{{ replyFeedback.message }}</p>
              <button class="text-btn" type="button" @click="goToReview">查看提交入口</button>
            </template>
          </div>
        </article>
      </div>
    </template>
    <p v-else-if="book" class="muted">尚未生成需求答疑清单。</p>
    <p v-else-if="!error" class="muted" role="status">正在读取需求答疑…</p>
 </section>
</template>
<style scoped>
.qa-panel, .qa-list { display: grid; gap: 12px; }
.qa-toolbar, .qa-version, .qa-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.qa-toolbar { justify-content: space-between; padding-bottom: 12px; border-bottom: 1px solid var(--line); }
.qa-version { gap: 12px; }
.qa-version-label { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 13px; color: var(--secondary); }
.qa-version-label select { padding: 6px 9px; border: 1px solid var(--line); border-radius: 6px; max-width: 100%; }
.qa-count, .qa-summary { font-size: 13px; color: var(--secondary); }
.qa-summary summary { width: fit-content; cursor: pointer; }
.qa-summary p, .qa-ask, .qa-details dd { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.6; }
.qa-summary p { margin: 7px 0 0; }
.qa-question { border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; background: var(--surface); }
.qa-question-header { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: 8px 12px; }
.qa-question h4 { margin: 0; }
.qa-title { display: flex; align-items: baseline; gap: 7px; text-align: left; width: 100%; min-height: 30px; padding: 4px 0; line-height: 1.45; overflow-wrap: anywhere; }
.qa-title svg { flex: none; align-self: flex-start; margin-top: 2px; color: var(--muted); }
.qa-title[aria-expanded="true"] svg { transform: rotate(90deg); }
.qa-question-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 8px; }
.qa-question-actions button:disabled { color: var(--muted); background: var(--ground); border-color: var(--line); cursor: not-allowed; }
.qa-ask { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; margin: 4px 0 0 23px; font-size: 14px; color: var(--secondary); }
.qa-ask span { margin-right: 8px; font-weight: 650; }
.qa-details { margin: 10px 0 0 23px; padding-top: 10px; border-top: 1px solid var(--line); }
.qa-details dl { display: grid; grid-template-columns: 84px minmax(0, 1fr); gap: 7px 10px; margin: 0; font-size: 14px; }
.qa-details dt { color: var(--muted); }
.qa-details dd { margin: 0; }
.qa-evidence { max-width: 100%; max-height: 320px; object-fit: contain; margin-top: 12px; border: 1px solid var(--line); border-radius: 6px; }
.qa-review-action, .qa-attachments { padding: 16px; border: 1px solid var(--line); border-radius: 10px; }
.qa-review-action {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: start;
  gap: 12px;
  background: var(--ground);
  scroll-margin-block: 16px;
}
.qa-review-action:focus { outline: 2px solid var(--accent); outline-offset: 2px; }
.qa-review-ready { background: #f8f6ff; border-color: #dad1fc; }
.qa-review-icon {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  border-radius: 9px;
  background: var(--surface);
  color: var(--secondary);
}
.qa-review-ready .qa-review-icon { background: var(--purple-soft); color: var(--accent); }
.qa-review-copy h3, .qa-attachment-copy h3 { margin: 0; font-size: 15px; line-height: 1.45; }
.qa-review-copy p, .qa-attachment-copy p {
  margin: 4px 0 0;
  color: var(--secondary);
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.qa-review-copy .qa-review-counts { font-weight: 600; color: var(--ink); }
.qa-review-submit { align-self: center; }
.qa-attachment-form { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.qa-attachment-copy { flex: 1 1 260px; min-width: 0; }
.qa-attachment-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.qa-file-picker { cursor: pointer; }
.qa-file-disabled { opacity: .6; cursor: not-allowed; }
.qa-file-disabled input { cursor: not-allowed; }
.qa-file-selection {
  flex-basis: 100%;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--ground);
}
.qa-file-name { display: flex; align-items: center; min-width: 0; gap: 8px; font-size: 14px; overflow-wrap: anywhere; }
.qa-file-name svg, .qa-file-icon { flex: none; color: var(--muted); }
.qa-replies { margin: 12px 0 0; padding: 0; list-style: none; }
.qa-replies li {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px 10px;
  padding: 10px 0;
  border-top: 1px solid var(--line);
}
.qa-replies li:last-child { padding-bottom: 0; }
.qa-file-info { display: grid; gap: 3px; overflow-wrap: anywhere; min-width: 0; }
.qa-file-info > * { justify-self: start; text-align: left; }
.qa-file-info a, .qa-file-info button {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  max-width: 100%;
  overflow: hidden;
  font-size: 14px;
}
.qa-file-info small, .qa-text-reply small { font-size: 12px; color: var(--muted); }
.qa-attachments > p, .qa-inline-feedback p { margin: 8px 0 0; }
.qa-review-copy .qa-review-notice, .qa-review-notice { color: #24604d; font-size: 13px; line-height: 1.6; }
.qa-inline-feedback { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; }
.qa-text-reply, .qa-inline-reply { margin-top: 12px; padding: 12px; border: 1px solid var(--line); border-radius: 8px; background: #f7f6fb; }
.qa-text-reply small { margin-left: 8px; }
.qa-text-reply p { margin: 5px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.qa-inline-reply .qa-tools { justify-content: flex-end; }

@media (max-width: 600px) {
  .qa-review-action { grid-template-columns: auto minmax(0, 1fr); }
  .qa-review-submit { grid-column: 1 / -1; width: 100%; }
  .qa-attachments, .qa-review-action { padding: 12px; }
  .qa-replies li { grid-template-columns: auto minmax(0, 1fr); }
  .qa-replies .badge { grid-column: 2; justify-self: start; }
  .qa-question-header { grid-template-columns: minmax(0, 1fr); }
  .qa-question-actions { justify-content: flex-start; padding-inline-start: 23px; }
  .qa-details { margin-inline-start: 0; }
  .qa-details dl { grid-template-columns: 70px minmax(0, 1fr); }
}
</style>
