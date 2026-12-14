<script setup lang="ts">
import { computed, onActivated, onDeactivated, ref, watch } from "vue";
import { Archive, ListChecks, Plus, Search } from "lucide-vue-next";
import Modal from "./Modal.vue";
import CaseDataPlan from "./CaseDataPlan.vue";
import type { Space, Ticket } from "./tickets";
import type { Catalog } from "./catalog";
import {
  changed,
  saveApproved,
  loadReview,
  decide,
  text,
  type ReviewRow,
  type ReviewBook,
  type Definition,
} from "./quality";
import PreflightPanel from "./PreflightPanel.vue";
const p = defineProps<{
  space: Space;
  ticket: Ticket;
  revision: string;
  catalog: Catalog;
}>();
const b = ref<ReviewBook>(),
  ids = ref<string[]>([]),
  err = ref(""),
  notice = ref(""),
  busy = ref(false),
  editor = ref<Definition>(),
  old = ref<ReviewRow>(),
  check = ref<InstanceType<typeof PreflightPanel>>();
const fields = [
  "用例标题",
  "测试模块",
  "前置条件",
  "操作步骤",
  "预期结果",
  "需求依据",
  "备注",
];
const reviewPage = ref(1),
  reviewQuery = ref("");
const scope = ref<"all" | "pending" | "approved">("all");
const coverageOpen = ref(false);
const refresh = ref(0);
const pageSize = 15;
const visibleRows = computed(() => {
  const term = reviewQuery.value.trim().toLowerCase();
  return (b.value?.cases ?? []).filter(r => {
    const approved = r.decision === "approved";
    const inScope = scope.value === "all" || (scope.value === "approved" ? approved : !approved);
    return inScope && (r.code + " " + r.definition["用例标题"]).toLowerCase().includes(term);
  });
});
const pageCount = computed(() =>
  Math.max(1, Math.ceil(visibleRows.value.length / pageSize)),
);
watch([reviewQuery, scope], () => {
  reviewPage.value = 1;
  ids.value = [];
});
watch(pageCount, (n) => {
  reviewPage.value = Math.min(reviewPage.value, n);
});
const reviewed = computed(() => b.value?.cases.filter((r) => r.decision === "approved") ?? []);
const pendingCount = computed(() => (b.value?.cases.length ?? 0) - reviewed.value.length);
const selectable = computed(() => visibleRows.value.filter(r => r.decision === "approved"));
const allSelected = computed(() => selectable.value.length > 0 && selectable.value.every(r => ids.value.includes(r.code)));
function selectAll() {
  ids.value = allSelected.value ? [] : selectable.value.map(r => r.code);
}
function reviewLabel(r: ReviewRow) {
  if (r.decision === "approved") return r.reviewSource === "two-rounds" ? "两轮评审通过" : "已评审";
  return r.decision === "returned" ? "已退回" : "待评审";
}
const canContinue = computed(() => b.value?.waiting && reviewed.value.length > 0 &&
  !pendingCount.value && !b.value.coverage.some(unit => unit.gap));
const reviewUpdates = watch(
  () => [p.space, p.ticket.id, p.ticket.status, p.revision, changed.value, refresh.value],
  async (_, __, cleanup) => {
    let ok = true;
    cleanup(() => (ok = false));
    try {
      const data = await loadReview(p.space, p.ticket);
      if (ok) {
        b.value = data;
        ids.value = ids.value.filter((id) =>
          data.cases.some((r) => r.code === id && r.decision === "approved"),
        );
      }
    } catch (e) {
      if (ok) err.value = (e as Error).message;
    }
  },
  { immediate: true },
);
onActivated(reviewUpdates.resume);
onDeactivated(reviewUpdates.pause);
async function storeApproved() {
  busy.value = true;
  err.value = notice.value = "";
  try {
    await saveApproved(
      p.space,
      p.catalog,
      p.ticket,
      (b.value?.cases ?? []).filter((r) => ids.value.includes(r.code)),
    );
    notice.value = "已将评审通过的版本保存到产品用例库。";
    ids.value = [];
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function edit(row?: ReviewRow) {
  old.value = row;
  editor.value = row
    ? JSON.parse(JSON.stringify(row.definition))
    : { 用例编号: "", 用例标题: "", 备注: "", 优先级: "中" };
  err.value = "";
}
async function act(action: "edit" | "revise" | "resume") {
  if (busy.value) return;
  busy.value = true;
  err.value = notice.value = "";
  try {
    if (action === "resume" && check.value && !(await check.value.check()))
      throw Error("请先完成执行前检查");
    if (
      action === "edit" &&
      (!editor.value?.["用例编号"] ||
        !editor.value["用例标题"] ||
        !editor.value["操作步骤"] ||
        !editor.value["预期结果"] ||
        !editor.value["需求依据"])
    )
      throw Error("请填写编号、标题、步骤、预期结果及验收依据");
    const draft = editor.value;
    if (action === "edit" && draft?.["测试数据方案"]) {
      draft["测试数据方案"] = draft["测试数据方案"].map(({ terminals, fallback_create, dataset, expected_count, share_read_only, ...item }: import("./casework").DataRequirement) => ({
        ...item,
        ...(terminals?.length ? { terminals } : {}),
        ...(item.mode === "select_or_create" ? { fallback_create } : {}),
        ...(dataset && (item.mode === "select" || item.mode === "select_or_create") ? { dataset, expected_count } : {}),
        ...(dataset && item.mode === "select" && share_read_only ? { share_read_only } : {}),
      }));
    }
    const rows =
      action === "edit"
        ? [{ code: editor.value!["用例编号"], definition: editor.value, token: old.value?.token ?? "" }]
        : [];
    await decide(p.space, p.ticket, action, rows, action === "resume");
    ids.value = [];
    editor.value = undefined;
    notice.value =
      action === "revise"
        ? "已提交执行器重新核对设计。"
        : action === "resume"
          ? "已提交本轮执行。"
          : "用例已保存，待执行器重新评审。";
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <section class="ticket-case-body" aria-label="用例评审">
    <p v-if="err && !editor" class="error" role="alert">
      {{ err }} <button class="text-btn" @click="err = ''; refresh++">刷新</button>
    </p>
    <p v-if="notice && !editor" class="notice" role="status">{{ notice }}</p>
    <p v-if="!b && !err" class="muted" role="status">正在读取评审用例…</p>
    <template v-if="b">
      <div class="case-scope-bar">
        <div class="case-scopes" role="group" aria-label="评审范围">
          <button :aria-pressed="scope === 'all'" @click="scope = 'all'">全部用例 <span>{{ b.cases.length }}</span></button>
          <button :aria-pressed="scope === 'pending'" @click="scope = 'pending'">待评审 <span>{{ pendingCount }}</span></button>
          <button :aria-pressed="scope === 'approved'" @click="scope = 'approved'">已评审 <span>{{ reviewed.length }}</span></button>
        </div>
        <div class="case-utilities">
          <button v-if="b.coverage.length" class="case-utility" :aria-expanded="coverageOpen"
            aria-controls="case-coverage" @click="coverageOpen = !coverageOpen">
            <ListChecks :size="16" aria-hidden="true" />验收覆盖
          </button>
          <button class="btn small" :disabled="b.active" @click="edit()"><Plus :size="15" aria-hidden="true" />补充用例</button>
        </div>
      </div>
      <section v-if="coverageOpen && b.coverage.length" id="case-coverage" class="case-coverage" aria-label="验收要点与覆盖情况">
        <h3>验收要点与覆盖情况</h3>
        <dl v-for="u in b.coverage" :key="u.id">
          <dt>{{ u.title }}</dt>
          <dd v-if="u.points?.length"><ul>
            <li v-for="(point, i) in u.points" :key="i">
              {{ point.rule }} · {{ point.caseIds.join("、") || "尚未覆盖" }}
              <details v-if="point.dimensions?.length">
                <summary>查看 {{ point.dimensions.length }} 个场景的覆盖关系</summary>
                <div v-for="(scenario, index) in point.dimensions" :key="index">
                  {{ scenario.axis }} · {{ scenario.value }} → {{ scenario.caseIds.join("、") }}
                </div>
              </details>
            </li>
          </ul></dd>
          <dd v-else>{{ u.caseIds.join("、") || (u.excluded ? "已说明排除依据" : "尚未覆盖") }}</dd>
        </dl>
      </section>
      <div v-if="b.waiting" class="review-next">
        <PreflightPanel v-if="canContinue" ref="check" :space="space" :project-id="ticket.projectId"
          :product-id="ticket.productId" :agent-id="ticket.agentId" :environments="ticket.testEnvironments ?? []" />
        <div class="case-utilities">
          <button class="btn small" :disabled="busy" @click="act('revise')">提交执行器重新评审</button>
          <button v-if="canContinue" class="btn primary small" :disabled="busy || b.active" @click="act('resume')">继续执行</button>
        </div>
      </div>
      <template v-if="b.cases.length">
        <div class="case-list-tools">
          <label class="search"><Search :size="16" aria-hidden="true" />
            <input type="search" v-model="reviewQuery" aria-label="筛选评审用例" placeholder="搜索用例编号或标题" />
          </label>
          <button class="btn small case-main-action" :disabled="busy || !ids.length" @click="storeApproved">
            <Archive :size="15" aria-hidden="true" />将所选用例入库（{{ ids.length }}）
          </button>
        </div>
        <table class="ticket-case-table review-table" aria-label="用例评审清单">
          <thead><tr>
            <th scope="col" class="case-check-cell"><label><input type="checkbox" :checked="allSelected"
              :indeterminate="ids.length > 0 && !allSelected" :disabled="!selectable.length" @change="selectAll"
              aria-label="选择当前筛选范围全部已评审用例" title="选择当前筛选范围全部已评审用例" />
              <span>全选当前范围已评审用例</span></label></th>
            <th scope="col">用例名称 / 编号</th><th scope="col" class="case-status-cell">评审状态</th>
            <th scope="col" class="case-action-cell">操作</th>
          </tr></thead>
          <tbody><tr v-for="r in visibleRows.slice((reviewPage - 1) * pageSize, reviewPage * pageSize)"
            :key="r.code" :class="{ picked: ids.includes(r.code) }">
            <td class="case-check-cell"><input v-model="ids" type="checkbox" :value="r.code"
              :aria-label="'选择评审用例 ' + r.code" :disabled="r.decision !== 'approved'" /></td>
            <td class="case-name-cell"><span class="case-title">{{ r.definition["用例标题"] }}</span><code>{{ r.code }}</code></td>
            <td class="case-status-cell"><span class="case-chip" :class="r.decision === 'approved' ? 'positive' : 'warning'">{{ reviewLabel(r) }}</span></td>
            <td class="case-action-cell"><button class="text-btn" :aria-label="(b.active ? '查看 ' : '查看 / 修改 ') + r.code"
              @click="edit(r)">{{ b.active ? "查看" : "查看 / 修改" }}</button></td>
          </tr></tbody>
        </table>
        <div v-if="!visibleRows.length" class="case-list-empty" role="status">
          <p>{{ reviewQuery ? "没有符合筛选条件的用例" : scope === "pending" ? "没有待评审的用例" : "没有已评审的用例" }}</p>
          <button v-if="reviewQuery" class="text-btn" @click="reviewQuery = ''">清除搜索</button>
        </div>
        <div class="case-list-footer">
          <span>共 {{ visibleRows.length }} 条<template v-if="ids.length"> · 已选 {{ ids.length }} 条</template></span>
          <div v-if="pageCount > 1" class="case-pages">
            <button class="btn small" :disabled="reviewPage === 1" @click="reviewPage--">上一页</button>
            <span>{{ reviewPage }} / {{ pageCount }}</span>
            <button class="btn small" :disabled="reviewPage === pageCount" @click="reviewPage++">下一页</button>
          </div>
        </div>
      </template>
      <div v-else class="case-list-empty"><p>暂无可评审的用例。</p></div>
    </template>
    <Modal v-if="editor" :title="old ? (b?.active ? '查看用例' : '查看 / 修改用例') : '补充用例'" wide @close="!busy && (editor = undefined)">
      <form @submit.prevent="!b?.active && act('edit')">
        <div class="modal-body form-body">
          <label class="field">用例编号<input v-model.trim="editor['用例编号']" :disabled="!!old || b?.active" /></label>
          <label v-for="k in fields" :key="k" class="field">{{ k }}
            <textarea :value="text(editor[k])" :readonly="b?.active" @input="editor[k] = ($event.target as HTMLTextAreaElement).value" />
          </label>
          <CaseDataPlan v-model="editor['测试数据方案']" :readonly="b?.active || busy" />
          <p v-if="err" class="error" role="alert">{{ err }}</p>
        </div>
        <footer class="modal-foot">
          <button type="button" class="btn" :disabled="busy" @click="editor = undefined">{{ b?.active ? "关闭" : "取消" }}</button>
          <button v-if="!b?.active" class="btn primary" :disabled="busy" type="submit">保存待评审版本</button>
        </footer>
      </form>
    </Modal>
  </section>
</template>
