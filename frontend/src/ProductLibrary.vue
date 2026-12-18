<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { FolderPlus, Layers, Upload } from "lucide-vue-next";
import Modal from "./Modal.vue";
import CaseImport from "./CaseImport.vue";
import ProductCaseScript from "./ProductCaseScript.vue";
import { priorityClass, priorityLabel } from "./caseMeta";
import { catalogPage, type CatalogPage } from "./productCases";
import { changed, saveSuite, text, type Revision, type Suite } from "./quality";
import type { Catalog, Entry } from "./catalog";
import { formatId, type Space } from "./tickets";

const p = defineProps<{
  space: Space;
  catalog: Catalog;
  product: Entry;
  revision?: string;
  scriptAdmin?: boolean;
}>();
const scriptCase = ref<Revision>();
const tab = ref<"cases" | "suites">("cases"),
  data = ref<CatalogPage>(),
  page = ref(1),
  size = 25;
const query = ref(""),
  search = ref(""),
  module = ref(""),
  terminal = ref(""),
  tag = ref("");
const loading = ref(true),
  error = ref(""),
  notice = ref(""),
  refresh = ref(0),
  importing = ref(false);
const editing = ref(false),
  current = ref<Suite>(),
  name = ref(""),
  selected = ref<number[]>([]),
  saving = ref(false),
  saveError = ref("");
const pages = computed(() =>
  Math.max(1, Math.ceil((data.value?.total ?? 0) / size)),
);
watch(query, (value, _, cleanup) => {
  const timer = setTimeout(() => {
    search.value = value.trim();
  }, 160);
  cleanup(() => clearTimeout(timer));
});
watch([search, module, terminal, tag], () => {
  page.value = 1;
});
watch(
  [
    page,
    search,
    module,
    terminal,
    tag,
    refresh,
    changed,
    () => p.space,
    () => p.product.id,
    () => p.revision,
  ],
  async (_, __, cleanup) => {
    let live = true;
    cleanup(() => {
      live = false;
    });
    loading.value = true;
    try {
      const result = await catalogPage(
        p.space,
        p.catalog,
        p.product.id,
        page.value,
        size,
        {
          search: search.value,
          module: module.value,
          terminal: terminal.value,
          tag: tag.value,
        },
      );
      if (live) {
        data.value = result;
        error.value = "";
      }
    } catch (e) {
      if (live) error.value = (e as Error).message;
    } finally {
      if (live) loading.value = false;
    }
  },
  { immediate: true },
);
function edit(s?: Suite) {
  name.value = s?.name ?? "";
  current.value = s;
  selected.value = s ? [...s.members] : [];
  query.value = search.value = module.value = terminal.value = tag.value = "";
  page.value = 1;
  saveError.value = notice.value = "";
  editing.value = true;
}
async function save() {
  if (!name.value.trim() || saving.value) return;
  saving.value = true;
  saveError.value = "";
  try {
    await saveSuite(p.space, p.catalog, p.product.id, {
      id: current.value?.id,
      version: current.value?.version,
      name: name.value.trim(),
      members: selected.value,
    });
    notice.value =
      "已保存「" +
      name.value.trim() +
      "」，共 " +
      selected.value.length +
      " 条用例。";
    editing.value = false;
    tab.value = "suites";
  } catch (e) {
    saveError.value = (e as Error).message;
  } finally {
    saving.value = false;
  }
}
function imported(message: string) {
  importing.value = false;
  query.value = search.value = module.value = terminal.value = tag.value = "";
  page.value = 1;
  tab.value = "cases";
  notice.value = message;
}
function sourceName(s: Revision["source"]) {
  return s.file ?? (s.ticket ? formatId(s.ticket) : "产品用例库");
}
function sourceHref(s: Revision["source"]) {
  return (
    "#" +
    p.space +
    "/tickets/" +
    s.ticket +
    (s.ref === "review" || s.ref === "release" ? "/cases" : "/report")
  );
}
</script>
<template>
  <section class="ticket-card quality case-library">
    <div class="ticket-card-head library-toolbar">
      <nav class="library-tabs" aria-label="产品用例库视图">
        <button :aria-pressed="tab === 'cases'" @click="tab = 'cases'">
          全部用例 <span>{{ data?.count ?? 0 }}</span>
        </button>
        <button :aria-pressed="tab === 'suites'" @click="tab = 'suites'">
          回归套件 <span>{{ data?.suites.length ?? 0 }}</span>
        </button>
      </nav>
      <div class="library-buttons">
        <button class="btn" @click="edit()">
          <FolderPlus :size="16" />新建回归套件
        </button>
        <button
          class="btn primary"
          @click="
            importing = true;
            notice = '';
          "
        >
          <Upload :size="16" />导入用例
        </button>
      </div>
    </div>
    <p v-if="notice" role="status" class="field-help">{{ notice }}</p>
    <p v-if="error" class="error" role="alert">
      {{ error }} <button class="text-btn" @click="refresh++">重试</button>
    </p>
    <p v-else-if="!data" role="status" class="empty">正在读取产品用例库…</p>
    <template v-else-if="tab === 'cases'">
      <div v-if="data.count" class="quality-filters">
        <input
          v-model="query"
          type="search"
          aria-label="搜索用例"
          placeholder="搜索编号、标题或模块"
        />
        <select v-model="module" aria-label="筛选模块">
          <option value="">全部模块</option>
          <option v-for="m in data.modules" :key="m">{{ m }}</option>
        </select>
        <select
          v-if="data.terminals.length"
          v-model="terminal"
          aria-label="筛选终端"
        >
          <option value="">全部终端</option>
          <option v-for="v in data.terminals" :key="v">{{ v }}</option>
        </select>
        <select v-if="data.tags.length" v-model="tag" aria-label="筛选标签">
          <option value="">全部标签</option>
          <option v-for="v in data.tags" :key="v">{{ v }}</option>
        </select>
      </div>
      <div v-if="!data.items.length" class="empty">
        <h3>{{ data.count ? "没有匹配的用例" : "这个产品还没有入库用例" }}</h3>
        <p>
          {{
            data.count
              ? "可以调整搜索条件。"
              : "可以直接导入已有用例，或在版本管理中确认上线后同步该版本的用例。"
          }}
        </p>
      </div>
      <div v-else class="admin-table-wrap">
        <table class="admin-table">
          <thead>
            <tr>
              <th>用例</th>
              <th>模块</th>
              <th>优先级</th>
              <th>当前修订</th>
              <th>来源</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="{ current: r, releasedVersion, history } in data.items"
              :key="r.item"
            >
              <td>
                <details>
                  <summary>
                    <strong>{{ r.definition["用例标题"] }}</strong>
                    <small>{{ r.definition["用例编号"] }}</small>
                  </summary>
                  <div class="case-definition">
                    <strong>操作步骤</strong>
                    <p>{{ text(r.definition["操作步骤"]) }}</p>
                    <strong>预期结果</strong>
                    <p>{{ text(r.definition["预期结果"]) }}</p>
                    <p v-if="r.tags.length">{{ r.tags.join(" · ") }}</p>
                    <button v-if="r.approved && scriptAdmin" class="text-btn" type="button" @click="scriptCase = r">
                      {{ r.scriptBound ? "编辑脚本绑定" : "配置已审核脚本" }}
                    </button>
                    <div v-if="history.length">
                      <strong>历史修订</strong>
                      <p v-for="h in history" :key="h.id">
                        第 {{ h.version }} 版 ·
                        <a
                          v-if="h.source.ticket"
                          :href="sourceHref(h.source)"
                          >{{ sourceName(h.source) }}</a><span v-else>{{
                          sourceName(h.source)
                        }}</span>
                      </p>
                    </div>
                  </div>
                </details>
              </td>
              <td>{{ r.definition["测试模块"] || "—" }}</td>
              <td><span class="priority-badge" :class="priorityClass(r.definition)">{{ priorityLabel(r.definition) }}</span></td>
              <td>
                第 {{ r.version }} 版
                <small v-if="releasedVersion">{{ releasedVersion }} 上线</small>
                <small v-if="r.scriptBound">已绑定脚本</small>
              </td>
              <td>
                <a v-if="r.source.ticket" :href="sourceHref(r.source)">{{
                  sourceName(r.source)
                }}</a
                ><span v-else>{{ sourceName(r.source) }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="pages > 1" class="pagination">
        <span>{{ data.total }} 条 · 第 {{ data.page }} / {{ pages }} 页</span
        ><button
          class="btn small"
          :disabled="data.page === 1 || loading"
          @click="page = data.page - 1"
        >
          上一页</button
        ><button
          class="btn small"
          :disabled="data.page === pages || loading"
          @click="page = data.page + 1"
        >
          下一页
        </button>
      </div>
    </template>
    <template v-else>
      <div v-if="!data.suites.length" class="empty">
        <h3>还没有回归套件</h3>
        <p>可先创建空套件，再从本产品的用例库添加成员。</p>
      </div>
      <div v-for="s in data.suites" :key="s.id" class="quality-row suite-entry">
        <Layers :size="18" />
        <div>
          <strong>{{ s.name }}</strong
          ><small>{{ s.members.length }} 条用例 · 套件 v{{ s.version }}</small>
        </div>
        <button
          class="text-btn"
          :aria-label="'编辑套件 ' + s.name"
          @click="edit(s)"
        >
          管理用例
        </button>
      </div>
    </template>
  </section>
  <CaseImport
    v-if="importing"
    :space="space"
    :catalog="catalog"
    :product="product"
    @close="importing = false"
    @done="imported"
  />
  <ProductCaseScript v-if="scriptCase" :space="space" :product-id="product.id" :revision="scriptCase"
    :environments="catalog.environments.filter(env => env.productId === product.id && env.enabled)"
    @close="scriptCase = undefined" @saved="message => { notice = message; scriptCase = undefined; refresh++; }"
  />
  <Modal
    v-if="editing"
    :title="current ? '编辑回归套件' : '新建回归套件'"
    wide
    @close="!saving && (editing = false)"
  >
    <form @submit.prevent="save">
      <div class="modal-body form-body quality">
        <label class="field"
          >套件名称<input
            v-model.trim="name"
            required
            maxlength="80"
            placeholder="例如 登录冒烟回归"
            autofocus
        /></label>
        <div class="field">
          <strong
            >套件成员 <small>已选 {{ selected.length }} 条</small></strong
          >
          <div v-if="data?.count" class="quality-filters">
            <input
              v-model="query"
              type="search"
              aria-label="搜索套件成员"
              placeholder="搜索产品用例"
            /><select v-model="module" aria-label="成员模块">
              <option value="">全部模块</option>
              <option v-for="m in data.modules" :key="m">{{ m }}</option>
            </select>
          </div>
          <div class="member-picker">
            <label
              v-for="{ current: r } in data?.items"
              :key="r.item"
              class="quality-option"
              ><input type="checkbox" v-model="selected" :value="r.id" /><span
                >{{ r.definition["用例编号"] }} ·
                {{ r.definition["用例标题"] }}</span
              ></label
            >
            <p v-if="!data?.items.length" class="muted">
              {{
                data?.count
                  ? "没有匹配的用例。"
                  : "库中暂无用例，可先保存空套件。"
              }}
            </p>
          </div>
          <div v-if="data && pages > 1" class="pagination">
            <button
              type="button"
              class="btn small"
              :disabled="data.page <= 1 || loading"
              @click="page = data.page - 1"
            >
              上一页</button
            ><span>{{ data.page }} / {{ pages }}</span
            ><button
              type="button"
              class="btn small"
              :disabled="data.page >= pages || loading"
              @click="page = data.page + 1"
            >
              下一页
            </button>
          </div>
        </div>
        <p v-if="saveError || error" role="alert" class="error">
          {{ saveError || error }}
        </p>
      </div>
      <footer class="modal-foot">
        <button
          type="button"
          class="btn"
          :disabled="saving"
          @click="editing = false"
        >
          取消</button
        ><button class="btn primary" :disabled="saving || !name.trim()">
          {{ saving ? "保存中…" : "保存套件" }}
        </button>
      </footer>
    </form>
  </Modal>
</template>
<style scoped>
.library-toolbar,
.library-buttons,
.library-tabs {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  flex-wrap: wrap;
}
.library-tabs {
  gap: 0.25rem;
}
.library-tabs button {
  border: 0;
  border-radius: 6px;
  padding: 0.55rem 0.8rem;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}
.library-tabs button[aria-pressed="true"] {
  color: var(--accent);
  background: var(--ground);
}
.library-tabs span {
  font-size: 0.8em;
  margin-left: 0.2em;
}
.case-definition {
  padding: 0.65rem 0;
  max-width: 46rem;
  white-space: pre-line;
}
.case-definition p {
  margin: 0.2rem 0 0.7rem;
}
.suite-entry > div {
  flex: 1;
}
.member-picker {
  max-height: 32vh;
  overflow: auto;
}
.member-picker label {
  padding: 0.5rem 0;
}
.admin-table summary {
  cursor: pointer;
}
</style>
