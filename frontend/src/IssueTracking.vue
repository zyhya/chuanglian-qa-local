<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api } from "./api";
import { createUuid } from "./uuid";
import type { Catalog } from "./catalog";
import type { RepositoryUpdate, Ticket, Space } from "./tickets";
import type { BatchReport } from "./executionReports";
import {
  library,
  changed,
  issueBook,
  sourceReport,
  draft,
  startRetest,
  type Library,
  type Issue,
  type IssueBook,
  type TargetInput,
} from "./quality";
import DefectList from "./DefectList.vue";
import Modal from "./Modal.vue";
import PreflightPanel from "./PreflightPanel.vue";
const p = defineProps<{
  space: Space;
  ticket: Ticket;
  catalog: Catalog;
  revision: string;
  history?: boolean;
  reportIndex?: ReadonlyMap<string, BatchReport>;
  readOnly?: boolean;
  personal?: boolean;
  runsHref?: string;
}>();
defineEmits<{ viewReport: [ref: string]; repositorySaved: [update: RepositoryUpdate] }>();
type RetestLibrary = {
  suites: Library["suites"];
  cases: Pick<
    Library["cases"][number],
    "id" | "version" | "approved" | "tags" | "definition"
  >[];
};
const personalTargets = ref<
  Pick<Catalog, "products" | "environments"> & {
    agentId?: number;
    environmentIds: number[];
  }
>();
const b = ref<IssueBook>(),
  simulated = ref("已通过"),
  current = ref<Issue>(),
  scope = ref(""),
  targets = ref<TargetInput[]>([]),
  libraries = ref<Record<number, RetestLibrary>>({}),
  proof = ref<Record<number, boolean>>({}),
  request = ref(""),
  impact = ref(""),
  busy = ref(false),
  err = ref(""),
  notice = ref("");
type Suggestion = {
  productId: number;
  product: string;
  suiteId: number;
  name: string;
  version: number;
  reason: string;
};
const suggested = ref<Suggestion[]>([]),
  searched = ref(false);
watch(scope, () => {
  suggested.value = [];
  searched.value = false;
});
async function suggest() {
  if (!scope.value.trim()) throw Error("请先填写研发改动范围");
  if (p.space === "team")
    suggested.value = await api(
      "tickets/" + p.ticket.id + "/regression-suggestions",
      "POST",
      { scope: scope.value },
    );
  else {
    const found: Suggestion[] = [];
    for (const product of products.value) {
      const b = await library(p.space, p.catalog, product.id);
      libraries.value[product.id] = b;
      for (const s of b.suites) {
        const why = reason(product.id, s.id);
        if (why)
          found.push({
            productId: product.id,
            product: product.name,
            suiteId: s.id,
            name: s.name,
            version: s.version,
            reason: why,
          });
      }
    }
    suggested.value = found;
  }
  searched.value = true;
}
async function accept(s: Suggestion) {
  await add(s.productId);
  const g = targets.value.find((g) => g.productId === s.productId)!;
  if (!g.suiteIds.includes(s.suiteId)) g.suiteIds.push(s.suiteId);
}
const products = computed(() =>
  (personalTargets.value ?? p.catalog).products.filter(
    (x) => x.projectId === p.ticket.projectId && x.enabled,
  ),
);
const environments = computed(
  () => (personalTargets.value ?? p.catalog).environments,
);
watch(
  () => [p.ticket.id, p.space, p.revision, changed.value],
  async (_, __, cleanup) => {
    let ok = true;
    cleanup(() => (ok = false));
    try {
      const d = await issueBook(p.space, p.ticket);
      if (ok) b.value = d;
    } catch (e) {
      if (ok) err.value = (e as Error).message;
    }
  },
  { immediate: true },
);
async function run(task: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  err.value = notice.value = "";
  try {
    await task();
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function add(id: number) {
  if (targets.value.some((g) => g.productId === id)) return;
  if (p.personal && p.space === "team") {
    const data = await api("tickets/" + p.ticket.id + "/retest-options/" + id);
    personalTargets.value = data.targets;
    libraries.value[id] = data.library;
  } else {
    libraries.value[id] = await library(p.space, p.catalog, id);
  }
  targets.value.push({
    productId: id,
    version: "",
    environmentIds:
      id === p.ticket.productId
        ? [
            ...(personalTargets.value?.environmentIds ??
              p.ticket.environmentIds ??
              []),
          ]
        : [],
    suiteIds: [],
    revisionIds: [],
  });
}
async function begin(i: Issue) {
  if (p.readOnly || !["ready", "verified"].includes(i.state)) return;
  if (
    !i.productId ||
    (!p.personal && !products.value.some((x) => x.id === i.productId))
  )
    throw Error("原缺陷缺少可用的产品，请先核对产品配置");
  if (!i.sources.length) throw Error("缺少原失败用例，无法发起复测");
  targets.value = [];
  proof.value = {};
  scope.value = i.resolution;
  simulated.value = "已通过";
  request.value = createUuid();
  impact.value = p.ticket.regressionScope ?? "";
  await add(i.productId);
  const original = targets.value[0];
  original.version = i.fixVersion;
  original.environmentIds = (
    i.record.environmentIds?.length
      ? i.record.environmentIds
      : original.environmentIds
  ).filter((id: number) =>
    environments.value.some(
      (e) => e.id === id && e.productId === i.productId && e.enabled,
    ),
  );
  current.value = i;
  if (p.space === "team" && !p.personal) {
    try {
      impact.value += (
        await api("tickets/" + p.ticket.id + "/impact-analysis?preview=true")
      ).content;
    } catch {
      /* Historical analysis is optional. */
    }
  }
}
function reason(id: number, sid: number) {
  const book = libraries.value[id],
    s = book?.suites.find((s) => s.id === sid);
  if (!s) return "";
  const keys = new Set(
    book.cases
      .filter((r) => s.members.includes(r.id))
      .flatMap((r) => [...r.tags, String(r.definition["测试模块"] || "")])
      .filter(Boolean),
  );
  for (const k of keys) {
    if (scope.value.includes(k)) return "改动范围匹配「" + k + "」";
    if (impact.value.includes(k)) return "历史影响分析涉及「" + k + "」";
  }
  return /公共|核心|不清楚|不明确/.test(scope.value) && s.name.includes("核心")
    ? "涉及公共或核心功能"
    : "";
}
watch(
  () => [scope.value, JSON.stringify(targets.value)],
  () => {
    request.value = createUuid();
  },
);
async function submit() {
  if (!current.value) return;
  if (p.readOnly || !["ready", "verified"].includes(current.value.state))
    throw Error("当前状态无法发起复测");
  if (
    !scope.value.trim() ||
    targets.value.some(
      (g) =>
        !g.version.trim() ||
        !g.environmentIds.length ||
        !proof.value[g.productId],
    )
  )
    throw Error("请补齐改动范围、各产品修复版本、环境和执行前检查");
  const id = await startRetest(
    p.space,
    p.catalog,
    p.ticket,
    current.value,
    request.value,
    scope.value,
    targets.value,
    simulated.value,
  );
  current.value = undefined;
  notice.value = "已建立复测批次 #" + id;
  b.value = await issueBook(p.space, p.ticket);
}
async function newBug(runId: number, code: string) {
  const r = await sourceReport(p.space, p.ticket, "b" + runId);
  const row = r.cases.find((c) => c.code === code);
  if (!row) throw Error("当批结果未就绪");
  const id = await draft(p.space, p.ticket, r, row);
  b.value = await issueBook(p.space, p.ticket);
  notice.value =
    "已关联缺陷 " +
    (b.value.issues.find((i) => i.id === id)?.number || "#" + id);
}
</script>
<template>
  <template v-if="!history">
    <DefectList
      v-if="b"
      :book="b"
      :ticket="ticket"
      :space="space"
      :busy="busy"
      :read-only="readOnly"
      :personal="personal"
      :runs-href="runsHref"
      @retest="run(() => begin($event))"
      @updated="notice = ''"
      @repository-saved="$emit('repositorySaved', $event)"
    />
    <p v-else-if="!err" class="muted" role="status">正在加载缺陷记录…</p>
    <p v-if="err && !current" class="error" role="alert">{{ err }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <Modal
      v-if="current"
      wide
      title="发起复测"
      :subtitle="current.number + ' · ' + current.record.title"
      @close="!busy && (current = undefined)"
    >
      <div class="modal-body form-body quality">
        <label v-if="space === 'demo'" class="field"
          >示例复测结果
          <select v-model="simulated">
            <option>已通过</option>
            <option>未通过</option>
            <option>阻塞</option>
          </select>
        </label>
        <label class="field"
          >修复说明与改动范围<textarea
            maxlength="6000"
            v-model.trim="scope"
            placeholder="例如：商品批量上架修复涉及库存更新"
          />
        </label>
        <div class="quality-actions">
          <button
            class="btn small"
            :disabled="busy || !scope.trim()"
            @click="run(suggest)"
          >
            推荐关联回归范围
          </button>
        </div>
        <div v-if="searched">
          <p v-if="!suggested.length" class="muted">
            未匹配到套件，可手动选择关联范围。
          </p>
          <div
            v-for="s in suggested"
            :key="s.productId + '-' + s.suiteId"
            class="quality-row"
          >
            <span
              >{{ s.product }} · {{ s.name }} v{{ s.version
              }}<small>{{ s.reason }}</small></span
            ><button
              class="text-btn"
              :disabled="
                targets.some(
                  (g) =>
                    g.productId === s.productId &&
                    g.suiteIds.includes(s.suiteId),
                )
              "
              @click="run(() => accept(s))"
            >
              加入本次范围
            </button>
          </div>
        </div>
        <p>
          原失败用例
          {{ current.sources.map((s) => s.code).join("、") }}
          将使用原失败用例定义，在下方选择的版本和环境复测。
        </p>
        <div v-for="g in targets" :key="g.productId" class="quality-item">
          <header>
            <strong>{{
              products.find((x) => x.id === g.productId)?.name
            }}</strong><button
              v-if="g.productId !== current.productId"
              class="text-btn"
              @click="targets = targets.filter((x) => x !== g)"
            >
              移除
            </button>
          </header>
          <label class="field"
            >本次修复 / 部署版本<input v-model.trim="g.version" maxlength="80"
          /></label>
          <fieldset>
            <legend>执行环境</legend>
            <label
              v-for="e in environments.filter(
                (e) => e.productId === g.productId && e.enabled,
              )"
              ><input
                type="checkbox"
                v-model="g.environmentIds"
                :value="e.id"
              />
              {{ e.name }}</label
            >
          </fieldset>
          <fieldset>
            <legend>关联回归套件</legend>
            <label v-for="s in libraries[g.productId]?.suites" :key="s.id"
              ><input
                type="checkbox"
                v-model="g.suiteIds"
                :value="s.id"
                :disabled="!s.members.length"
              />
              {{ s.name }} v{{ s.version }}
              {{ s.members.length ? "" : "· 空套件" }}
              <small>{{ reason(g.productId, s.id) }}</small></label
            >
            <p v-if="!libraries[g.productId]?.suites.length" class="muted">
              该产品暂无套件。
            </p>
          </fieldset>
          <details>
            <summary>选择单条库用例</summary>
            <label v-for="r in libraries[g.productId]?.cases" :key="r.id"
              ><input
                type="checkbox"
                v-model="g.revisionIds"
                :value="r.id"
                :disabled="r.approved === false"
              />
              {{ r.definition["用例标题"] }} v{{ r.version }}
              {{ r.approved === false ? "· 待用例评审" : "" }}</label
            >
          </details>
          <PreflightPanel
            :space="space"
            :project-id="ticket.projectId"
            :product-id="g.productId"
            :agent-id="personalTargets?.agentId ?? ticket.agentId"
            :submitter="personal"
            :environments="
              environments.filter(
                (e) =>
                  g.environmentIds.includes(e.id) &&
                  e.productId === g.productId,
              )
            "
            @ready="proof[g.productId] = $event"
          />
        </div>
        <label class="field"
          >增加同项目关联产品<select
            :value="''"
            @change="
              run(() => add(Number(($event.target as HTMLSelectElement).value)))
            "
          >
            <option value="" disabled>选择关联产品</option>
            <option
              v-for="p in products.filter(
                (x) => !targets.some((g) => g.productId === x.id),
              )"
              :value="p.id"
            >
              {{ p.name }}
            </option>
          </select></label
        >
        <p v-if="err" class="error" role="alert">{{ err }}</p>
        <p class="muted">修复后即可发起复测，无需等待主测试全部结束。与主测试执行并行时，重叠的关联回归用例、独立数据准备批次或其他复测会自动排队；使用共享桌面时也会等待空闲。</p>
      </div>
      <footer class="modal-foot">
        <button
          class="btn"
          :disabled="busy"
          @click="
            current = undefined;
            err = '';
          "
        >
          取消
        </button>
        <button class="btn primary" :disabled="busy" @click="run(submit)">
          确认范围并发起复测
        </button>
      </footer>
    </Modal>
  </template>
  <section v-else class="ticket-card quality">
    <h2>修复验证批次</h2>
    <article v-for="r in b?.retests" :key="r.id" class="quality-item">
      <header>
        <strong
          >复测批次 #{{ r.id }} ·
          {{
            b?.issues.find((i) => i.id === r.issue)?.number ||
            "缺陷 #" + r.issue
          }}</strong
        ><span>整批 {{ r.overall }}</span>
      </header>
      <p>
        原缺陷复测 <b>{{ r.original }}</b> · 关联回归 <b>{{ r.regression }}</b>
      </p>
      <p>{{ r.scope }}</p>
      <div v-for="g in r.groups" :key="g.run" class="batch-entry">
        <details>
          <summary>
            {{ g.target.product || "产品 #" + g.target.productId }} ·
            {{ g.target.version }} ·
            {{ g.target.testEnvironments?.map((e) => e.name).join("、") }} ·
            第 {{ g.number ?? g.run }} 批
          </summary>
          <div v-for="a in g.items" :key="a.code" class="quality-row">
            <span
              >{{ a.code }} · {{ a.title
              }}<small>{{
                a.sources
                  .map((s) =>
                    s.kind === "original"
                      ? "原失败用例 " + s.ref
                      : (s.name || "库用例") +
                        (s.version ? " v" + s.version : "") +
                        " · 用例修订 #" +
                        s.revision,
                  )
                  .join("、")
              }}</small></span
            ><b>{{ a.status }}</b
            ><button
              v-if="
                !readOnly &&
                a.status === '未通过' &&
                !a.sources.some((s) => s.kind === 'original')
              "
              class="text-btn"
              @click="run(() => newBug(g.run, a.code))"
            >
              登记关联新缺陷
            </button>
          </div>
        </details>
        <button
          v-if="reportIndex?.has('b' + g.run)"
          type="button"
          class="btn small"
          :aria-label="'查看报告 · 第 ' + (g.number ?? g.run) + ' 批'"
          @click="$emit('viewReport', 'b' + g.run)"
        >
          查看报告
        </button>
      </div>
    </article>
    <p v-if="history && !b?.retests.length" class="muted">尚无修复验证批次。</p>
    <p v-if="err" class="error" role="alert">{{ err }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
  </section>
</template>
