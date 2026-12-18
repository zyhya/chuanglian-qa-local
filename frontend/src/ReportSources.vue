<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api } from "./api";
import { priorityClass, priorityLabel } from "./caseMeta";
import type { Catalog } from "./catalog";
import type { Space, Ticket } from "./tickets";
import {
  changed,
  issueBook,
  sourceReport,
  saveCases,
  draft,
  text,
  type Report,
  type ReportRow,
  type IssueBook,
} from "./quality";
const p = defineProps<{
  space: Space;
  catalog: Catalog;
  ticket: Ticket;
  revision: string;
  batch: string;
}>();
const b = ref<IssueBook>(),
  report = ref<Report>(),
  ids = ref<string[]>([]),
  tags = ref(""),
  link = ref<number>(),
  err = ref(""),
  notice = ref(""),
  busy = ref(false);
const page = ref(1),
  pages = computed(() =>
    Math.max(1, Math.ceil((report.value?.cases.length ?? 0) / 25)),
  );
watch(() => p.batch, () => {
  page.value = 1;
});
watch(pages, (n) => {
  page.value = Math.min(page.value, n);
});
const available = computed(
  () => report.value?.cases.filter((r) => r.definition) ?? [],
);
const missing = ref<ReportRow>(),
  repair = ref({ title: "", steps: "", expected: "", basis: "" });
watch(
  () => [p.ticket.id, p.ticket.status, p.space, p.revision, changed.value],
  async (_, __, cleanup) => {
    let ok = true;
    cleanup(() => (ok = false));
    try {
      const d = await issueBook(p.space, p.ticket);
      if (ok) {
        b.value = d;
      }
    } catch (e) {
      if (ok) err.value = (e as Error).message;
    }
  },
  { immediate: true },
);
watch(
  () => [p.batch, p.space, p.ticket.id, p.ticket.status, changed.value, p.revision],
  async (_, __, cleanup) => {
    let ok = true;
    cleanup(() => (ok = false));
    report.value = undefined;
    ids.value = [];
    missing.value = undefined;
    if (!p.batch) return;
    try {
      const d = await sourceReport(p.space, p.ticket, p.batch);
      if (ok) report.value = d;
    } catch (e) {
      if (ok) err.value = (e as Error).message;
    }
  },
  { immediate: true },
);
async function run(action: () => Promise<string>) {
  busy.value = true;
  err.value = notice.value = "";
  try {
    notice.value = await action();
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function save() {
  const r = report.value!;
  await saveCases(
    p.space,
    p.catalog,
    p.ticket,
    r,
    r.cases.filter((c) => ids.value.includes(c.code)),
    tags.value
      .split(/[,，、]/)
      .map((s) => s.trim())
      .filter(Boolean),
  );
  return "所选用例版本已保存到所属产品。";
}
async function bug(row: ReportRow) {
  const id = await draft(p.space, p.ticket, report.value!, row, link.value);
  return "已关联平台缺陷 #" + id + "，可在缺陷报告中查看。";
}
async function fill() {
  const d = repair.value;
  if (!d.title || !d.steps || !d.expected || !d.basis)
    throw Error("请补齐当批用例定义与验收依据");
  const code = missing.value!.code;
  await api(
    "tickets/" + p.ticket.id + "/report-cases/" + encodeURIComponent(p.batch) + "/definition",
    "POST",
    {
      code,
      definition: {
        用例编号: code,
        用例标题: d.title,
        操作步骤: d.steps,
        预期结果: d.expected,
        需求依据: d.basis,
      },
    },
  );
  changed.value++;
  return "已记录 QA 补录的当批定义。";
}
</script>
<template>
  <section class="ticket-card quality">
    <h2>当批报告用例</h2>
    <p v-if="report && !report.cases.length" class="muted">
      该批次尚无可核对的逐条执行记录。
    </p>
    <template v-if="report?.cases.length"
      ><p>
        {{ report.target.product || ticket.product }} ·
        {{ report.target.version }} · {{ report.cases.length }} 条
      </p>
      <label
        ><input
          type="checkbox"
          :checked="
            ids.length > 0 &&
            ids.length === report.cases.filter((r) => r.definition).length
          "
          @change="
            ids = available.every((r) => ids.includes(r.code))
              ? []
              : available.map((r) => r.code)
          "
        />
        选择可入库用例</label
      >
      <div
        v-for="r in report.cases.slice((page - 1) * 25, page * 25)"
        :key="r.code"
        class="quality-row"
      >
        <input
          type="checkbox"
          v-model="ids"
          :value="r.code"
          :disabled="!r.definition"
          :aria-label="'保存 ' + r.code"
        />
        <details>
          <summary>
            {{ r.code }} ·
            {{ r.definition?.["用例标题"] || "缺少当批用例定义" }}
            <span v-if="r.definition" class="priority-badge" :class="priorityClass(r.definition)">{{ priorityLabel(r.definition) }}</span>
          </summary>
          <p>{{ text(r.definition?.["操作步骤"]) }}</p>
          <p>{{ text(r.definition?.["预期结果"]) }}</p>
          <p>{{ r.outcome.actual_result || r.outcome.reason }}</p>
          <p v-for="s in r.sources" :key="JSON.stringify(s)">
            {{
              s.kind === "original"
                ? "原失败批次 " + s.ref
                : (s.name || "产品用例库") +
                  (s.version ? " v" + s.version : "") +
                  " · 用例修订 #" +
                  s.revision
            }}
          </p>
          <small v-if="space === 'team' && r.signature"
            >当批定义 {{ r.signature.slice(0, 12) }}</small
          >
        </details>
        <span>{{ r.outcome.status }}</span>
        <button
          v-if="!r.definition && space === 'team'"
          class="text-btn"
          @click="
            missing = r;
            repair = { title: '', steps: '', expected: '', basis: '' };
          "
        >
          补录定义
        </button>
        <button
          v-if="r.outcome.status === '未通过'"
          class="text-btn"
          :disabled="busy"
          @click="run(() => bug(r))"
        >
          {{ link ? "关联缺陷" : "登记待确认缺陷" }}
        </button>
      </div>
      <div v-if="pages > 1" class="pagination">
        <span>第 {{ page }} / {{ pages }} 页</span
        ><button class="btn small" :disabled="page === 1" @click="page--">
          上一页</button
        ><button class="btn small" :disabled="page === pages" @click="page++">
          下一页
        </button>
      </div>
      <label
        v-if="
          b?.issues.some(
            (i) =>
              i.productId === report?.target.productId && !['closed','retest'].includes(i.state),
          )
        "
        class="field"
        >失败用例关联到<select v-model="link">
          <option :value="undefined">新建待确认缺陷</option>
          <option
            v-for="i in b.issues.filter(
              (i) =>
                i.productId === report?.target.productId &&
                !['closed','retest'].includes(i.state),
            )"
            :value="i.id"
          >
            {{ i.number }} {{ i.record.title }}
          </option>
        </select></label
      >
      <div v-if="missing" class="quality-editor">
        <h3>补录 {{ missing.code }}</h3>
        <input v-model.trim="repair.title" placeholder="用例标题" /><textarea
          v-model="repair.steps"
          placeholder="当批操作步骤"
        /><textarea
          v-model="repair.expected"
          placeholder="当批预期结果"
        /><input v-model="repair.basis" placeholder="验收依据" /><button
          class="btn"
          @click="run(fill)"
        >
          保存补录定义
        </button>
      </div>
      <div class="quality-actions">
        <input
          v-model="tags"
          aria-label="用例标签"
          placeholder="用例标签，用逗号分隔"
        /><button
          class="btn primary"
          :disabled="busy || !ids.length"
          @click="run(save)"
        >
          确认当批定义并保存到用例库（{{ ids.length }}）
        </button>
      </div></template
    >
    <a :href="'#' + space + '/tickets/' + ticket.id + '/defects'"
      >查看缺陷与复测</a
    >
    <p v-if="err" class="error" role="alert">{{ err }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
  </section>
</template>
