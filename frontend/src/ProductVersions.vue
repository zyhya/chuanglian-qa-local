<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api } from "./api";
import Modal from "./Modal.vue";
import type { Catalog } from "./catalog";
import { changed, seedLibrary } from "./quality";
import { releaseVersion, type Release } from "./productCases";
import { Pencil, Plus } from "lucide-vue-next";
import {
  formatId,
  ticketStates,
  ticketStatus,
  type Space,
  type Ticket,
  type TicketRow,
} from "./tickets";

type VersionRow = {
  id?: number;
  version: string;
  count: number;
  latest: number | null;
  ticketId?: number | null;
  published?: number | null;
};
type Page<T> = { items: T[]; total: number; page: number };
const props = defineProps<{
  productId: number;
  version?: string;
  href: string;
  space: Space;
  catalog: Catalog;
  demoTickets?: Ticket[];
  demoVersions?: string[];
  saveDemoVersion: (productId: number, name: string, previous?: string) => void;
  revision?: string;
}>();
const emit = defineEmits<{ regression: [version: string] }>();
const releasing = ref<VersionRow>(),
  preview = ref<Release>(),
  releaseError = ref(""),
  working = ref(false),
  notice = ref("");
async function inspectRelease(row: VersionRow) {
  releasing.value = row;
  preview.value = undefined;
  releaseError.value = notice.value = "";
  working.value = true;
  try {
    preview.value = await releaseVersion(
      props.space,
      props.catalog,
      props.productId,
      row.version,
      row.id,
      props.demoTickets ?? [],
    );
  } catch (e) {
    releaseError.value = (e as Error).message;
  } finally {
    working.value = false;
  }
}
async function publish() {
  const row = releasing.value,
    expected = preview.value?.token;
  if (!row || !expected || working.value) return;
  working.value = true;
  releaseError.value = "";
  try {
    const r = await releaseVersion(
      props.space,
      props.catalog,
      props.productId,
      row.version,
      row.id,
      props.demoTickets ?? [],
      expected,
    );
    notice.value = `${r.version} 已上线，产品用例库新增 ${r.added} 条、更新 ${r.updated} 条、沿用 ${r.unchanged} 条。`;
    releasing.value = undefined;
    refresh.value++;
  } catch (e) {
    releaseError.value = (e as Error).message;
    preview.value = undefined;
  } finally {
    working.value = false;
  }
}
const page = ref(1);
const size = 10;
const versions = ref<VersionRow[]>([]);
const tickets = ref<TicketRow[]>([]);
const total = ref(0);
const current = ref(1);
const loading = ref(true);
const error = ref("");
const refresh = ref(0);
const editor = ref<VersionRow | "new">();
const name = ref("");
const saveError = ref("");
const saving = ref(false);
function edit(row: VersionRow | "new") {
  editor.value = row;
  name.value = row === "new" ? "" : row.version;
  saveError.value = "";
}
async function save() {
  const row = editor.value;
  const version = name.value.trim();
  if (!row || !version || saving.value) return;
  saving.value = true;
  saveError.value = "";
  try {
    if (props.space === "demo") {
      props.saveDemoVersion(
        props.productId,
        version,
        row === "new" ? undefined : row.version,
      );
    } else {
      const url = `products/${props.productId}/versions`;
      if (row === "new") await api(url, "POST", { version });
      else
        await api(url + "/" + row.id, "PUT", {
          version,
          previous: row.version,
        });
    }
    if (row === "new") page.value = 1;
    editor.value = undefined;
    refresh.value++;
  } catch (e) {
    saveError.value = (e as Error).message;
  } finally {
    saving.value = false;
  }
}
const pages = computed(() => Math.max(1, Math.ceil(total.value / size)));
const date = new Intl.DateTimeFormat("zh-CN", {
  dateStyle: "short",
  timeStyle: "short",
  timeZone: "Asia/Shanghai",
});

function showPage(data: Page<VersionRow> | Page<TicketRow>) {
  total.value = data.total;
  current.value = data.page;
}
function localPage<T>(rows: T[]): Page<T> {
  const current = Math.min(
    page.value,
    Math.max(1, Math.ceil(rows.length / size)),
  );
  return {
    items: rows.slice((current - 1) * size, current * size),
    total: rows.length,
    page: current,
  };
}
watch(
  [
    page,
    refresh,
    changed,
    () => props.revision,
    () => props.demoTickets,
    () => props.demoVersions,
  ],
  async (_, __, onCleanup) => {
    let stale = false;
    onCleanup(() => {
      stale = true;
    });
    const params = new URLSearchParams({
      page: String(page.value),
      size: String(size),
    });
    try {
      if (props.demoTickets) {
        const rows = props.demoTickets.filter(
          (row) => row.productId === props.productId,
        );
        if (props.version) {
          const data = localPage(
            rows
              .filter((row) => row.version === props.version)
              .map((row) => ({ ...row, status: row.executionStatus ?? row.status }))
              .sort((a, b) => b.id - a.id),
          );
          tickets.value = data.items;
          showPage(data);
        } else {
          const groups = new Map<string, VersionRow>();
          for (const version of props.demoVersions ?? []) {
            groups.set(version, { version, count: 0, latest: null });
          }
          for (const row of rows) {
            const group = groups.get(row.version) ?? {
              version: row.version,
              count: 0,
              latest: 0,
            };
            group.count++;
            group.latest = Math.max(group.latest ?? 0, row.created);
            group.ticketId = group.count === 1 ? row.id : null;
            groups.set(row.version, group);
          }
          const data = localPage(
            [...groups.values()].sort(
              (a, b) =>
                Number(!b.count) - Number(!a.count) ||
                (b.latest ?? 0) - (a.latest ?? 0),
            ),
          );
          const released = seedLibrary(props.catalog, props.productId).releases;
          versions.value = data.items.map((row) => ({
            ...row,
            published: released?.[row.version]?.published,
          }));
          showPage(data);
        }
      } else if (props.version) {
        params.set("product_id", String(props.productId));
        params.set("version", props.version);
        const data: Page<TicketRow> = await api("tickets?" + params);
        if (stale) return;
        tickets.value = data.items;
        showPage(data);
      } else {
        const data: Page<VersionRow> = await api(
          `products/${props.productId}/versions?${params}`,
        );
        if (stale) return;
        versions.value = data.items;
        showPage(data);
      }
      error.value = "";
    } catch (e) {
      if (!stale) error.value = (e as Error).message;
    } finally {
      if (!stale) loading.value = false;
    }
  },
  { immediate: true },
);
</script>

<template>
  <section class="panel admin-panel">
    <div class="panel-heading">
      <h2>{{ version ? version + " · 提测单" : "版本列表" }}</h2>
      <div v-if="version">
        <button class="btn" @click="emit('regression', version)">
          选择套件回归
        </button>
        <a class="btn" :href="href">返回版本列表</a>
      </div>
      <button v-else class="btn primary" @click="edit('new')">
        <Plus :size="16" />新增版本
      </button>
    </div>
    <p v-if="notice" class="field-help" role="status">{{ notice }}</p>
    <p v-if="error" class="notice" role="alert">
      {{ error }} <button class="text-btn" @click="refresh++">重试</button>
    </p>
    <div v-else-if="loading" class="empty" role="status">
      正在读取版本提测记录…
    </div>
    <div v-else-if="!total" class="empty">
      <h3>{{ version ? "该版本暂无关联提测单" : "该产品暂无提测版本" }}</h3>
      <p v-if="!version">可先新增版本，后续提测时选择对应版本。</p>
    </div>
    <div v-else class="admin-table-wrap">
      <table class="admin-table responsive-admin">
        <thead>
          <tr v-if="version">
            <th>提测单</th>
            <th>执行状态</th>
            <th>提交时间</th>
          </tr>
          <tr v-else>
            <th>版本</th>
            <th>关联提测</th>
            <th>上线状态</th>
            <th>最近提测时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody v-if="version">
          <tr v-for="ticket in tickets" :key="ticket.id">
            <td>
              <a
                class="catalog-name-link"
                :href="`#${space}/tickets/${ticket.id}`"
                >{{ ticket.title }}</a
              >
              <small>{{ formatId(ticket.id) }}</small>
            </td>
            <td data-label="执行状态">
              <span class="badge" :class="ticket.status">{{
                ticketStates[ticketStatus(ticket.status, ticket.resultSuite)]
              }}</span>
            </td>
            <td data-label="提交时间">{{ date.format(ticket.created) }}</td>
          </tr>
        </tbody>
        <tbody v-else>
          <tr v-for="row in versions" :key="row.version">
            <td>
              <a
                class="catalog-name-link"
                :href="
                  row.ticketId
                    ? `#${space}/tickets/${row.ticketId}`
                    : `${href}/${encodeURIComponent(row.version)}`
                "
                >{{ row.version }}</a
              >
            </td>
            <td data-label="关联提测">{{ row.count }} 单</td>
            <td data-label="上线状态">
              {{ row.published ? "已上线" : "待确认上线"
              }}<small v-if="row.published">{{
                date.format(row.published)
              }}</small>
            </td>
            <td data-label="最近提测时间">
              {{ row.latest ? date.format(row.latest) : "—" }}
            </td>
            <td class="admin-actions-cell">
              <button class="text-btn" @click="emit('regression', row.version)">
                选择套件回归
              </button>
              <button class="text-btn" @click="inspectRelease(row)">
                {{ row.published ? "同步用例" : "确认上线" }}
              </button>
              <button
                class="text-btn"
                :aria-label="'编辑版本 ' + row.version"
                @click="edit(row)"
              >
                <Pencil :size="14" /> 编辑
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="!error && pages > 1" class="pagination">
      <span>第 {{ current }} / {{ pages }} 页</span>
      <button
        class="btn small"
        :disabled="current === 1"
        @click="page = current - 1"
      >
        上一页
      </button>
      <button
        class="btn small"
        :disabled="current === pages"
        @click="page = current + 1"
      >
        下一页
      </button>
    </div>
  </section>
  <Modal
    v-if="releasing"
    :title="releasing.published ? '同步上线版本用例' : '确认版本上线'"
    @close="!working && (releasing = undefined)"
  >
    <div class="modal-body form-body">
      <strong>{{ releasing.version }}</strong>
      <p v-if="preview">
        本版本关联 {{ preview.tickets }} 张提测单，共
        {{ preview.total }} 条用例。新增 {{ preview.added }} 条，更新
        {{ preview.updated }} 条，沿用 {{ preview.unchanged }} 条。
      </p>
      <p v-if="preview" class="field-help">
        确认后，将该版本的用例同步到产品用例库，回归套件随之更新。
      </p>
      <p v-if="working" role="status">正在处理…</p>
      <p v-if="releaseError" role="alert" class="error">
        {{ releaseError }}
        <button class="text-btn" @click="inspectRelease(releasing)">
          重新预览
        </button>
      </p>
    </div>
    <footer class="modal-foot">
      <button class="btn" :disabled="working" @click="releasing = undefined">
        关闭
      </button>
      <button
        class="btn primary"
        :disabled="
          working || !preview || !!(preview.published && !preview.pending)
        "
        @click="publish"
      >
        {{
          releasing.published
            ? preview?.pending
              ? "确认同步"
              : "已同步"
            : "确认上线并同步用例"
        }}
      </button>
    </footer>
  </Modal>
  <Modal
    v-if="editor"
    :title="editor === 'new' ? '新增版本' : '编辑版本'"
    @close="!saving && (editor = undefined)"
  >
    <form @submit.prevent="save">
      <div class="modal-body form-body">
        <label class="field"
          >版本号<input
            v-model.trim="name"
            required
            maxlength="80"
            placeholder="例如 v1.3"
            autofocus
        /></label>
        <small v-if="editor !== 'new' && editor.count" class="field-help"
          >保存后，关联的 {{ editor.count }} 张提测单会同步显示新版本号。</small
        >
        <p v-if="saveError" class="error" role="alert">{{ saveError }}</p>
      </div>
      <footer class="modal-foot">
        <button
          class="btn"
          type="button"
          :disabled="saving"
          @click="editor = undefined"
        >
          取消
        </button>
        <button class="btn primary" :disabled="saving || !name.trim()">
          {{ saving ? "保存中…" : "保存" }}
        </button>
      </footer>
    </form>
  </Modal>
</template>
