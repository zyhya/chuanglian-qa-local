<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { ImagePlus, Send, Sparkles, X } from "lucide-vue-next";
import { api } from "./api";
import TicketExecutionChat from "./TicketExecutionChat.vue";
import { demoFile } from "./materials";
import { type Space, type Ticket } from "./tickets";
import { askDemoChat, demoChatHistory, type ChatHistory, type ChatImage, type ChatSource, type ChatTurn } from "./ticketChat";
import { createUuid } from "./uuid";

const props = defineProps<{ space: Space; ticketId: number; demoTicket?: Ticket; embedded?: boolean; personal?: boolean;
  executionAllowed?: boolean }>();
const demo = props.space === "demo";
const path = `${props.personal ? "submitter/" : ""}tickets/${props.ticketId}/ai-chat`;
const href = `#${props.space}/${props.personal ? "my-tickets" : "tickets"}/${props.ticketId}`;
const turns = ref<ChatTurn[]>([]);
const before = ref<number | null>(null);
const ready = ref(false);
const executing = ref(false);
const canExecute = computed(() => !props.personal && props.executionAllowed);
const sending = ref(false);
const loadingEarlier = ref(false);
const unavailable = ref("");
const executor = ref("");
const loadError = ref("");
const sendError = ref("");
const draft = ref("");
const composing = ref(false);
type DraftImage = { file: File; url: string };
const images = ref<DraftImage[]>([]);
const demoImageUrls = ref<Record<string, string>>({});
const transcript = ref<HTMLElement>();
const composer = ref<HTMLTextAreaElement>();
const controller = new AbortController();
const pending = computed(() => turns.value.some(turn => turn.status === "queued" || turn.status === "running"));
const canSend = computed(() => ready.value && !pending.value && !sending.value && !unavailable.value && (!demo || Boolean(props.demoTicket)));
const imageTypes = ["image/png", "image/jpeg", "image/webp"];
const imageAccept = [...imageTypes, ".png", ".jpg", ".jpeg", ".webp"].join(",");
const examples = ["这次执行的主要结果是什么？", "目前有哪些待确认的需求？", "修复后建议先回归什么？"];
const clock = new Intl.DateTimeFormat("zh-CN", { dateStyle: "short", timeStyle: "short", timeZone: "Asia/Shanghai" });
let timer = 0;
let loadedEarlier = false;
let refreshing = false;
let attempt: { question: string; requestId: string; images: DraftImage[] } | undefined;

function imageUrl(image: ChatImage) {
  return demo ? demoImageUrls.value[image.id] : `/api/${path}/images/${image.id}`;
}

async function loadDemoImage(image: ChatImage) {
  if (image.id in demoImageUrls.value) return;
  demoImageUrls.value[image.id] = "";
  try {
    const file = await demoFile(String(image.id));
    if (!controller.signal.aborted) demoImageUrls.value[image.id] = URL.createObjectURL(file);
  } catch {
    // Saved metadata still identifies an image whose local file is unavailable.
  }
}

function update(items: ChatTurn[], scroll = true) {
  const list = transcript.value;
  const nearBottom = !list || list.scrollHeight - list.scrollTop - list.clientHeight < 80;
  const current = new Map(turns.value.map(turn => [turn.id, turn]));
  for (const turn of items) {
    const previous = current.get(turn.id);
    if ((previous?.status === "answered" || previous?.status === "failed") && previous.status !== turn.status) continue;
    current.set(turn.id, turn);
    if (demo) for (const image of turn.images ?? []) void loadDemoImage(image);
  }
  turns.value = Array.from(current.values()).sort((a, b) => a.id - b.id);
  if (scroll && nearBottom) void nextTick(() => {
    if (transcript.value) transcript.value.scrollTop = transcript.value.scrollHeight;
  });
}

async function read(cursor?: number): Promise<ChatHistory> {
  if (demo) return demoChatHistory(props.ticketId, cursor);
  return api(path + (cursor === undefined ? "" : `?before=${cursor}`), "GET", undefined, controller.signal);
}

function showReadError(error: unknown) {
  if (controller.signal.aborted) return;
  loadError.value = (error as Error).message;
  if (props.personal) {
    ready.value = false;
    turns.value = [];
    before.value = null;
    loadedEarlier = false;
  }
}

async function refresh() {
  if (refreshing || controller.signal.aborted) return;
  refreshing = true;
  try {
    const data = await read();
    if (controller.signal.aborted) return;
    unavailable.value = data.unavailable;
    executor.value = data.executor || "";
    if (!loadedEarlier) before.value = data.before;
    update(data.turns);
    loadError.value = "";
    ready.value = true;
  } catch (error) {
    showReadError(error);
  } finally {
    refreshing = false;
  }
}

async function loadEarlier() {
  if (before.value === null || loadingEarlier.value) return;
  loadingEarlier.value = true;
  try {
    const data = await read(before.value);
    if (controller.signal.aborted) return;
    const list = transcript.value;
    const height = list?.scrollHeight ?? 0;
    loadedEarlier = true;
    before.value = data.before;
    update(data.turns, false);
    await nextTick();
    if (list) list.scrollTop += list.scrollHeight - height;
  } catch (error) {
    showReadError(error);
  } finally {
    loadingEarlier.value = false;
  }
}

function choose(question: string) {
  draft.value = question;
  composer.value?.focus();
}

function sourceHref(source: ChatSource) {
  if (source.section === "details") return href;
  const section = `${href}/${source.section}`;
  return source.reportRef ? `${section}/${encodeURIComponent(source.reportRef)}` : section;
}

function addImages(files: File[]) {
  if (!files.length || !ready.value || sending.value) return;
  const all = [...images.value.map(({ file }) => file), ...files];
  if (all.length > 4) {
    sendError.value = "每条消息最多发送 4 张图片。";
    return;
  }
  if (files.some(file => !imageTypes.includes(file.type) && (file.type || !/\.(png|jpe?g|webp)$/i.test(file.name)))) {
    sendError.value = "请选择 PNG、JPEG 或 WebP 图片。";
    return;
  }
  if (all.some(file => !file.size || file.size > 5 * 1024 * 1024) ||
      all.reduce((size, file) => size + file.size, 0) > 10 * 1024 * 1024) {
    sendError.value = "每张图片最多 5 MB，合计最多 10 MB，图片不能为空。";
    return;
  }
  sendError.value = "";
  images.value = [...images.value, ...files.map(file => ({ file, url: URL.createObjectURL(file) }))];
}

function pickImages(event: Event) {
  const input = event.target as HTMLInputElement;
  addImages(Array.from(input.files ?? []));
  input.value = "";
}

function pasteImages(event: ClipboardEvent) {
  const files = Array.from(event.clipboardData?.files ?? []).filter(file => file.type.startsWith("image/"));
  if (!files.length) return;
  if (!event.clipboardData?.getData("text/plain")) event.preventDefault();
  addImages(files);
}

function removeImage(image: DraftImage) {
  URL.revokeObjectURL(image.url);
  images.value = images.value.filter(item => item !== image);
  sendError.value = "";
}

function clearImages() {
  for (const image of images.value) URL.revokeObjectURL(image.url);
  images.value = [];
}

function enter(event: KeyboardEvent) {
  if (event.shiftKey || event.isComposing || composing.value || event.keyCode === 229) return;
  event.preventDefault();
  if (!event.repeat) void submit();
}

async function submit() {
  const question = draft.value.trim();
  if (!canSend.value || (!question && !images.value.length)) return;
  if (attempt?.question !== question || attempt.images !== images.value) {
    attempt = { question, requestId: createUuid(), images: images.value };
  }
  sending.value = true;
  sendError.value = "";
  try {
    const files = attempt.images.map(({ file }) => file);
    const message = { requestId: attempt.requestId, question };
    let body: typeof message | FormData = message;
    if (!demo && files.length) {
      const form = new FormData();
      form.set("message", JSON.stringify(message));
      for (const file of files) form.append("image", file);
      body = form;
    }
    const turn = demo && props.demoTicket ? await askDemoChat(props.demoTicket, question, files) : await api(path, "POST", body, controller.signal);
    attempt = undefined;
    if (controller.signal.aborted) return;
    if (draft.value.trim() === question) draft.value = "";
    clearImages();
    update([turn]);
  } catch (error) {
    if (!controller.signal.aborted) sendError.value = (error as Error).message;
  } finally {
    sending.value = false;
  }
}

onMounted(() => {
  void refresh();
  if (!demo) timer = window.setInterval(() => { if (!document.hidden) void refresh(); }, 2500);
});
onBeforeUnmount(() => {
  controller.abort();
  window.clearInterval(timer);
  clearImages();
  for (const url of Object.values(demoImageUrls.value)) if (url) URL.revokeObjectURL(url);
});
</script>

<template>
  <section class="ticket-chat" :class="embedded ? 'ticket-chat-embedded' : 'ticket-card'"
    :aria-labelledby="embedded ? undefined : 'ticket-chat-title'">
    <div v-if="canExecute" class="chat-mode" aria-label="小测模式">
      <button class="btn small" type="button" :aria-pressed="!executing" @click="executing = false">咨询</button>
      <button class="btn small" type="button" :aria-pressed="executing" @click="executing = true">执行模式</button>
    </div>
    <TicketExecutionChat v-if="canExecute && executing" :space="space" :ticket-id="ticketId" />
    <template v-else>
    <header>
      <h2 v-if="!embedded" id="ticket-chat-title"><Sparkles :size="18" aria-hidden="true" />AI 对话</h2>
      <p v-if="demo" class="muted">示例工作区 · 模拟答复</p>
      <p v-else class="muted"><template v-if="executor">{{ executor }} · </template>{{ personal ? "对话记录仅对你的账号可见。" : "对话对有提测列表权限的成员可见。" }}</p>
    </header>
    <p v-if="loadError" class="error" role="alert">{{ loadError }}</p>
    <button v-if="loadError && !ready" type="button" class="btn small" @click="refresh">重新读取</button>
    <div v-if="!ready && !loadError" class="chat-empty" role="status">正在读取对话…</div>
    <div v-else-if="ready && !turns.length" class="chat-empty">
      <h3>询问本单的需求、结果或回归范围</h3>
      <div class="chat-starters">
        <button v-for="question in examples" :key="question" type="button" class="btn small" @click="choose(question)">{{ question }}</button>
      </div>
    </div>
    <div v-else-if="ready" ref="transcript" class="chat-history" role="log" aria-label="本单对话记录" tabindex="0">
      <button v-if="before !== null" type="button" class="text-btn older" :disabled="loadingEarlier" @click="loadEarlier">加载更早消息</button>
      <article v-for="turn in turns" :key="turn.id" class="chat-turn">
        <div class="chat-question">
          <div class="chat-meta"><strong>{{ turn.author }}</strong><time :datetime="new Date(turn.created).toISOString()">{{ clock.format(turn.created) }}</time></div>
          <p v-if="turn.question">{{ turn.question }}</p>
          <div v-if="turn.images?.length" class="chat-images">
            <template v-for="image in turn.images" :key="image.id">
              <a v-if="imageUrl(image)" :href="imageUrl(image)" target="_blank" rel="noopener" :aria-label="'查看图片 ' + image.name">
                <img :src="imageUrl(image)" :alt="image.name" loading="lazy" />
              </a>
              <small v-else>{{ image.name }}</small>
            </template>
          </div>
        </div>
        <div class="chat-answer">
          <strong>{{ demo ? '示例 AI' : 'AI 分析' }}</strong>
          <p v-if="turn.status === 'queued' || turn.status === 'running'" class="muted">{{ turn.status === 'queued' ? '等待分析…' : '正在分析本单资料…' }}</p>
          <template v-else-if="turn.status === 'failed'">
            <p class="error">{{ turn.error }}</p>
            <button v-if="turn.question" type="button" class="text-btn" @click="choose(turn.question)">填入原问题</button>
          </template>
          <template v-else>
            <p>{{ turn.answer }}</p>
            <div v-if="turn.sources.length" class="chat-sources" aria-label="引用来源">
              <a v-for="source in turn.sources" :key="source.section" class="text-btn" :href="sourceHref(source)">{{ source.label }}</a>
            </div>
          </template>
        </div>
      </article>
    </div>
    <p v-if="unavailable" class="error" role="status">{{ unavailable }}</p>
    <p v-if="sendError" class="error" role="alert">{{ sendError }}</p>
    <form class="chat-compose" @submit.prevent="submit">
      <label for="ticket-chat-question">给小测发消息</label>
      <textarea id="ticket-chat-question" ref="composer" v-model="draft" rows="3" maxlength="4000"
        :disabled="!ready" placeholder="输入消息，也可以粘贴图片" aria-describedby="ticket-chat-shortcuts"
        @compositionstart="composing = true" @compositionend="composing = false"
        @keydown.enter="enter" @paste="pasteImages" />
      <div v-if="images.length" class="chat-images" aria-label="待发送图片">
        <div v-for="image in images" :key="image.url" class="chat-image-draft">
          <img :src="image.url" :alt="image.file.name" />
          <button type="button" class="icon-btn" :disabled="sending" :aria-label="'移除图片 ' + image.file.name" @click="removeImage(image)">
            <X :size="14" aria-hidden="true" />
          </button>
        </div>
      </div>
      <div class="chat-compose-actions">
        <label class="upload-label" title="每条最多 4 张，每张最多 5 MB，合计最多 10 MB">
          <ImagePlus :size="16" aria-hidden="true" />添加图片
          <input type="file" :accept="imageAccept" multiple aria-label="添加图片" :disabled="!ready || sending" @change="pickImages" />
        </label>
        <small id="ticket-chat-shortcuts">Enter 发送 · Shift+Enter 换行</small>
        <button type="submit" class="btn primary" :disabled="!canSend || (!draft.trim() && !images.length)"><Send :size="16" aria-hidden="true" />发送</button>
      </div>
    </form>
    </template>
  </section>
</template>

<style scoped>
.ticket-chat { display:grid; gap:16px; }
.ticket-chat h2 { margin:0 0 5px; }
.ticket-chat header p { margin:0; }
.chat-mode { display:flex; gap:8px; }
.chat-mode [aria-pressed="true"] { border-color:var(--accent); color:var(--accent); }
.chat-empty, .chat-history { border-top:1px solid var(--line); padding-top:16px; }
.chat-empty { min-height:130px; }
.chat-starters, .chat-sources { display:flex; flex-wrap:wrap; gap:8px; }
.chat-starters .btn { white-space:normal; text-align:left; }
.chat-history { max-height: min(58vh, 660px); padding-inline-end:4px; overflow-y:auto; }
.chat-turn { display:grid; gap:10px; margin-bottom:18px; }
.chat-question, .chat-answer { padding:12px 14px; border-radius:9px; overflow-wrap:anywhere; }
.chat-question { justify-self:end; width:fit-content; max-width:92%; background:#f0ecfb; }
.chat-answer { border:1px solid var(--line); }
.chat-turn p { margin:6px 0 0; white-space:pre-wrap; }
.chat-meta { display:flex; flex-wrap:wrap; gap:5px 12px; align-items:center; }
.chat-meta time { color:var(--secondary); font-size:12px; }
.chat-sources { margin-top:8px; }
.chat-sources a { border:1px solid var(--line); border-radius:6px; padding:3px 8px; }
.chat-compose { display:grid; gap:8px; border-top:1px solid var(--line); padding-top:12px; }
.chat-compose label { font-weight:600; }
.chat-compose textarea {
  width:100%; resize:vertical; padding:10px 12px; font:inherit; line-height:1.55;
  color:var(--ink); background:var(--surface); border:1px solid var(--line); border-radius:8px;
}
.chat-compose textarea:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
.chat-compose-actions { display:flex; align-items:center; flex-wrap:wrap; gap:8px 12px; }
.chat-compose-actions small { color:var(--secondary); }
.chat-compose-actions .btn { margin-inline-start:auto; }
.chat-images { display:flex; flex-wrap:wrap; gap:8px; margin-top:4px; }
.chat-images img { display:block; width:88px; height:72px; object-fit:cover; border:1px solid var(--line); border-radius:8px; }
.chat-image-draft { position:relative; }
.chat-image-draft .icon-btn { position:absolute; inset:3px 3px auto auto; background:var(--surface); width:24px; height:24px; }
.older { margin:0 auto 10px; display:flex; }
.ticket-chat-embedded {
  display:flex; flex:1; flex-direction:column; min-height:0; padding:16px clamp(16px, 3vw, 24px);
  overflow-y:auto; overscroll-behavior:contain;
}
.ticket-chat-embedded > * { flex-shrink:0; }
.ticket-chat-embedded .chat-history {
  flex:1; min-height:110px; max-height:none; overscroll-behavior:contain;
}
.ticket-chat-embedded .chat-empty h3 { margin:0 0 10px; font-size:14px; }
.ticket-chat-embedded .chat-compose { margin-top:auto; }
</style>
