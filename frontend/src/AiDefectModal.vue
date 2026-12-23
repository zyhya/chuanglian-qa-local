<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { CheckCircle2, RefreshCw, RotateCcw, Sparkles } from "lucide-vue-next";
import { api } from "./api";
import Modal from "./Modal.vue";
import {
  demoIssueIntake,
  intakeComplete,
  intakeWarning,
  type IntakeDraft,
  type IntakeView,
} from "./issueIntake";
import { confirmIssueIntake } from "./quality";
import { createUuid } from "./uuid";
import type { Space, Ticket } from "./tickets";

type DraftRow = IntakeDraft & { selected: boolean };
const props = defineProps<{ space: Space; ticket: Ticket }>();
const emit = defineEmits<{ close: []; created: [count: number] }>();

const text = ref("");
const reporter = ref("");
const view = ref<IntakeView>();
const drafts = ref<DraftRow[]>([]);
const ignored = ref<{ text: string; reason: string }[]>([]);
const error = ref("");
const busy = ref(false);
const requestId = ref(createUuid());
let timer: ReturnType<typeof setTimeout> | undefined;

watch([text, reporter], () => {
  if (!view.value || view.value.state === "failed") requestId.value = createUuid();
});

const analyzing = computed(() => view.value?.state === "analyzing");
const ready = computed(() => view.value?.state === "ready");
const selected = computed(() => drafts.value.filter(item => item.selected));
const incomplete = computed(() => selected.value.filter(item => !intakeComplete(item)).length);
const canConfirm = computed(() =>
  ready.value && selected.value.length > 0 && incomplete.value === 0 && !busy.value,
);
const profileLabel = computed(() => {
  const p = view.value?.profile;
  if (!p?.model && !p?.provider) return "";
  return [p.provider || (p.engine === "codex" ? "Codex" : p.engine), p.model, p.effort]
    .filter(Boolean).join(" · ");
});

function stopPolling() {
  if (timer) clearTimeout(timer);
  timer = undefined;
}

function hydrate(next: IntakeView) {
  view.value = next;
  if (next.state === "ready" && !drafts.value.length) {
    drafts.value = next.result.issues.map(item => ({ ...item, selected: true }));
    ignored.value = next.result.ignored ?? [];
  }
}

function poll(id: number) {
  stopPolling();
  timer = setTimeout(async () => {
    try {
      const next = await api("tickets/" + props.ticket.id + "/issue-intakes/" + id) as IntakeView;
      if (next.state === "analyzing") {
        view.value = next;
        poll(id);
      } else if (next.state === "failed") {
        view.value = next;
        error.value = next.error || "AI 文案识别失败，请返回修改后重试。";
      } else {
        hydrate(next);
      }
    } catch (e) {
      error.value = (e as Error).message;
    }
  }, 750);
}

async function analyze() {
  const source = text.value.trim();
  if (!source) {
    error.value = "请先粘贴需要识别的缺陷文案。";
    return;
  }
  error.value = "";
  stopPolling();
  if (props.space === "demo") {
    const result = demoIssueIntake(source);
    hydrate({
      id: Date.now(), ticketId: props.ticket.id, state: "ready", reporter: reporter.value.trim(), text: source,
      result, error: "", profile: { engine: "demo", model: "本地示例识别" }, created: Date.now(),
    });
    return;
  }
  busy.value = true;
  try {
    const created = await api("tickets/" + props.ticket.id + "/issue-intakes", "POST", {
      requestId: requestId.value,
      reporter: reporter.value.trim(),
      text: source,
    }) as IntakeView;
    hydrate(created);
    if (created.state === "analyzing") poll(created.id);
    else if (created.state === "failed") error.value = created.error || "分析失败，请重新分析。";
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

function backToEditor() {
  stopPolling();
  view.value = undefined;
  drafts.value = [];
  ignored.value = [];
  error.value = "";
  requestId.value = createUuid();
}

async function confirm() {
  if (!view.value || !canConfirm.value) return;
  const items: IntakeDraft[] = selected.value.map(({ selected: _selected, ...item }) => ({
    ...item,
    title: item.title.trim(),
    module: item.module.trim() || "未归类",
    severityReason: item.severityReason.trim(),
    preconditions: item.preconditions.trim(),
    steps: item.steps.trim(),
    expected: item.expected.trim(),
    actual: item.actual.trim(),
    data: item.data.trim(),
    evidenceNote: item.evidenceNote.trim(),
    sourceText: item.sourceText.trim(),
  }));
  busy.value = true;
  error.value = "";
  try {
    const result = await confirmIssueIntake(props.space, props.ticket, view.value.id, items, view.value.reporter);
    emit("created", result.issues.length);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

onBeforeUnmount(stopPolling);
</script>

<template>
  <Modal
    title="AI 文案建缺陷"
    :subtitle="`QA-${String(ticket.id).padStart(4, '0')} · ${ticket.title}`"
    wide
    @close="!busy && emit('close')"
  >
    <div class="modal-body ai-intake">
      <template v-if="!view">
        <div class="intake-guide">
          <Sparkles :size="20" aria-hidden="true" />
          <div>
            <strong>粘贴一条或多条缺陷描述</strong>
            <p>AI 会按独立问题拆分，提取标题、模块、复现步骤、预期结果与实际结果。确认后创建为「待确认」缺陷，不会自动确认、分配或关闭。</p>
          </div>
        </div>
        <label class="field">缺陷文案
          <textarea v-model="text" rows="11" maxlength="30000" :disabled="busy"
            placeholder="例如：\n1、写跟进弹窗多选跟进动作后，选择框只显示一个名称，未回显全部已选内容&#10;2、线索导入模板的跟进时间未限制输入格式，应该只允许合法的日期时间" />
        </label>
        <label class="field">提出人 <b aria-hidden="true">*</b>
          <input v-model="reporter" maxlength="80" :disabled="busy" required placeholder="填写提出缺陷的人员，例如：测试人员姓名；平台发现填「平台」" />
        </label>
        <p class="field-help">支持编号列表、逐行描述或整段文字，最多 30000 个字符。使用当前提测单的模型；本机 Codex CLI 未登录时，复用平台已配置的同模型 API 通道。</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <footer class="modal-foot">
          <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
          <button type="button" class="btn primary" :disabled="busy || !text.trim() || !reporter.trim()" @click="analyze">
            <Sparkles :size="15" aria-hidden="true" />{{ busy ? "正在提交…" : "AI 识别并整理" }}
          </button>
        </footer>
      </template>

      <template v-else-if="analyzing">
        <div class="intake-analyzing" role="status">
          <RefreshCw :size="23" class="spin" aria-hidden="true" />
          <div><strong>正在拆分并整理缺陷</strong><p>正在识别独立问题并整理为待确认缺陷，请稍候…</p></div>
        </div>
        <p class="field-help">模型只会整理当前粘贴的文案，不会执行页面操作或修改缺陷状态。</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <footer class="modal-foot">
          <button type="button" class="btn" @click="emit('close')">关闭窗口</button>
        </footer>
      </template>

      <template v-else-if="view.state === 'failed'">
        <p class="error" role="alert">{{ error || view.error || "AI 文案识别失败，请稍后重试。" }}</p>
        <p class="field-help">返回后可修改或缩短文案再分析；不会创建任何缺陷。</p>
        <footer class="modal-foot">
          <button type="button" class="btn" @click="emit('close')">关闭</button>
          <button type="button" class="btn primary" @click="backToEditor">返回修改文案</button>
        </footer>
      </template>

      <template v-else>
        <div class="intake-summary">
          <CheckCircle2 :size="20" aria-hidden="true" />
          <div>
            <strong>识别出 {{ drafts.length }} 条缺陷，已选择 {{ selected.length }} 条</strong>
            <p>提出人：{{ view.reporter || "—" }}</p>
            <p v-if="profileLabel">本次识别模型：{{ profileLabel }}</p>
            <p v-if="ignored.length">另有 {{ ignored.length }} 段说明未计入缺陷，已在下方列出。</p>
          </div>
        </div>

        <details v-if="ignored.length" class="intake-ignored">
          <summary>未作为缺陷创建的内容（{{ ignored.length }}）</summary>
          <ul><li v-for="(item, index) in ignored" :key="index"><span>{{ item.text }}</span><small>{{ item.reason }}</small></li></ul>
        </details>

        <div v-if="!drafts.length" class="intake-empty">
          <strong>没有识别到可创建的缺陷</strong>
          <p>请返回修改文案，补充具体现象或预期结果后重新识别。</p>
        </div>

        <div v-else class="intake-drafts">
          <article v-for="(item, index) in drafts" :key="index" class="intake-draft"
            :class="{ excluded: !item.selected, incomplete: item.selected && !intakeComplete(item) }">
            <header>
              <label class="draft-select">
                <input v-model="item.selected" type="checkbox" :aria-label="'创建第 ' + (index + 1) + ' 条缺陷'" />
                <span>第 {{ index + 1 }} 条</span>
              </label>
              <span class="case-chip" :class="intakeComplete(item) ? 'positive' : 'warning'">
                {{ intakeComplete(item) ? "信息完整" : "待补充" }}
              </span>
            </header>
            <p v-if="item.selected && intakeWarning(item)" class="draft-warning" role="status">{{ intakeWarning(item) }}</p>
            <div class="form-grid">
              <label class="field draft-title">缺陷标题
                <input v-model="item.title" maxlength="300" placeholder="概括具体缺陷现象" />
              </label>
              <label class="field">测试模块
                <input v-model="item.module" maxlength="120" placeholder="所属模块" />
              </label>
              <label class="field">严重程度
                <select v-model="item.severity">
                  <option value="待评估">待评估</option>
                  <option value="致命">致命</option>
                  <option value="严重">严重</option>
                  <option value="一般">一般</option>
                  <option value="轻微">轻微</option>
                </select>
              </label>
              <label v-if="item.severity !== '待评估'" class="field">严重程度判定依据
                <textarea v-model="item.severityReason" rows="2" maxlength="2000" placeholder="说明影响范围及原文依据" />
              </label>
              <label class="field draft-wide">复现步骤 / 触发路径
                <textarea v-model="item.steps" rows="3" maxlength="6000" placeholder="写清入口、角色、操作和触发条件" />
              </label>
              <label class="field">预期结果
                <textarea v-model="item.expected" rows="2" maxlength="4000" placeholder="应出现的可核对结果" />
              </label>
              <label class="field">实际结果
                <textarea v-model="item.actual" rows="2" maxlength="4000" placeholder="实际观察到的错误现象" />
              </label>
              <details class="intake-more draft-wide">
                <summary>前置条件、测试数据与证据说明</summary>
                <div class="form-grid">
                  <label class="field">前置条件
                    <textarea v-model="item.preconditions" rows="2" maxlength="4000" />
                  </label>
                  <label class="field">测试数据 / 记录
                    <textarea v-model="item.data" rows="2" maxlength="2000" />
                  </label>
                  <label class="field draft-wide">证据说明
                    <textarea v-model="item.evidenceNote" rows="2" maxlength="6000" />
                  </label>
                </div>
              </details>
              <details v-if="item.sourceText" class="intake-source draft-wide">
                <summary>对应原文</summary><p>{{ item.sourceText }}</p>
              </details>
            </div>
          </article>
        </div>

        <p v-if="selected.length && incomplete" class="draft-block-note" role="alert">
          已选缺陷中有 {{ incomplete }} 条缺少标题、复现步骤、预期结果、实际结果或严重程度依据，请补充或取消勾选对应条目。
        </p>
        <p v-else-if="!selected.length && drafts.length" class="field-help">请至少勾选一条需要创建的缺陷。</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>

        <footer class="modal-foot">
          <button type="button" class="btn" :disabled="busy" @click="backToEditor">
            <RotateCcw :size="14" aria-hidden="true" />返回修改文案
          </button>
          <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
          <button type="button" class="btn primary" :disabled="!canConfirm" @click="confirm">
            <Sparkles :size="15" aria-hidden="true" />{{ busy ? "创建中…" : `创建 ${selected.length} 条待确认缺陷` }}
          </button>
        </footer>
      </template>
    </div>
  </Modal>
</template>

<style scoped>
.ai-intake { max-height: 78vh; overflow: auto; display: grid; gap: 13px; }
.ai-intake .field { margin: 0; }
.intake-guide, .intake-summary, .intake-analyzing {
  display: flex; align-items: flex-start; gap: 11px; padding: 12px 14px;
  border: 1px solid #d8d2f2; border-radius: 9px; background: #f7f4ff;
}
.intake-guide svg, .intake-summary svg { flex: none; color: var(--accent); margin-top: 2px; }
.intake-guide strong, .intake-guide p, .intake-summary strong, .intake-summary p, .intake-analyzing p { margin: 0; }
.intake-guide p, .intake-summary p, .intake-analyzing p { color: var(--secondary); font-size: 13px; margin-top: 3px; }
.intake-analyzing { align-items: center; }
.intake-drafts { display: grid; gap: 12px; }
.intake-draft {
  border: 1px solid var(--line); border-radius: 9px; padding: 12px; background: var(--surface);
  display: grid; gap: 9px;
}
.intake-draft.excluded { background: #f8f9fb; opacity: .72; }
.intake-draft.incomplete { border-color: #e7c693; background: #fffaf2; }
.intake-draft > header { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.draft-select { display: inline-flex; align-items: center; gap: 7px; font-weight: 600; cursor: pointer; }
.draft-select input { accent-color: var(--accent); width: 15px; height: 15px; }
.draft-warning { margin: 0; padding: 7px 9px; border-radius: 6px; background: #fff1d9; color: #8a4b08; font-size: 13px; }
.draft-title { grid-column: span 2; }
.draft-wide { grid-column: 1 / -1; }
.intake-more, .intake-source {
  border: 1px solid var(--line); border-radius: 7px; padding: 8px 10px; background: var(--ground);
}
.intake-more summary, .intake-source summary, .intake-ignored summary { cursor: pointer; color: var(--secondary); font-size: 13px; }
.intake-more .form-grid { margin-top: 9px; }
.intake-source p { margin: 8px 0 0; color: var(--secondary); white-space: pre-wrap; overflow-wrap: anywhere; }
.intake-ignored { border: 1px solid var(--line); border-radius: 8px; padding: 9px 11px; background: var(--ground); }
.intake-ignored ul { list-style: none; margin: 8px 0 0; padding: 0; display: grid; gap: 6px; }
.intake-ignored li { display: flex; gap: 10px; justify-content: space-between; font-size: 13px; }
.intake-ignored li span { min-width: 0; overflow-wrap: anywhere; }
.intake-ignored li small { flex: none; color: var(--secondary); }
.intake-empty { padding: 24px 12px; text-align: center; color: var(--secondary); }
.intake-empty strong { display: block; color: var(--ink); margin-bottom: 5px; }
.draft-block-note { margin: 0; color: #8a4b08; font-size: 13px; }
.spin { animation: intake-spin 1.2s linear infinite; flex: none; }
@keyframes intake-spin { to { transform: rotate(360deg); } }
@media (max-width: 720px) {
  .draft-title { grid-column: auto; }
  .intake-ignored li { flex-direction: column; gap: 2px; }
  .ai-intake { max-height: 84vh; }
}
@media (prefers-reduced-motion: reduce) { .spin { animation: none; } }
</style>
