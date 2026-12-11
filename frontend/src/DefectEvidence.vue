<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  ChevronLeft,
  ChevronRight,
  Download,
  ExternalLink,
  FileText,
  ImageOff,
  Maximize2,
} from "lucide-vue-next";
import { api } from "./api";
import type { Space } from "./tickets";
import Modal from "./Modal.vue";

type Evidence = {
  key: string;
  path: string;
  name: string;
  ref: string;
  image: boolean;
};
const p = defineProps<{
  space: Space;
  ticketId: number;
  issueId: number;
  editable: boolean;
}>();
const notes = defineModel<string>({ required: true });
const endpoint = computed(
  () => "tickets/" + p.ticketId + "/issues/" + p.issueId + "/evidence",
);
const src = (file: Evidence) => "/api/" + endpoint.value + "/" + file.key;
const files = ref<Evidence[]>([]),
  failed = ref(new Set<string>()),
  active = ref(-1);
const loading = ref(false),
  error = ref("");
const images = computed(() => files.value.filter((file) => file.image));
const attachments = computed(() => files.value.filter((file) => !file.image));
const current = computed(() => images.value[active.value]);
const description = computed(() => {
  const names = new Set(files.value.map((f) => f.path));
  return notes.value
    .split(/\r?\n/)
    .filter(
      (line) =>
        !names.has(line.trim().replaceAll("\\", "/").replace(/^\.\//, "")),
    )
    .join("\n")
    .trim();
});
watch(
  () => [p.space, endpoint.value],
  async (_, __, cleanup) => {
    const controller = new AbortController();
    cleanup(() => controller.abort());
    files.value = [];
    failed.value.clear();
    active.value = -1;
    error.value = "";
    loading.value = p.space === "team";
    if (!loading.value) return;
    try {
      const result = await api(
        endpoint.value,
        "GET",
        undefined,
        controller.signal,
      );
      if (!controller.signal.aborted) files.value = result;
    } catch (e) {
      if (!controller.signal.aborted) error.value = (e as Error).message;
    } finally {
      if (!controller.signal.aborted) loading.value = false;
    }
  },
  { immediate: true },
);
function move(step: number) {
  active.value =
    (active.value + step + images.value.length) % images.value.length;
}
</script>
<template>
  <section class="evidence" aria-label="相关证据">
    <header>
      <strong>相关证据</strong>
      <span v-if="images.length">{{ images.length }} 张图片</span>
      <div class="packs"><slot /></div>
    </header>
    <p v-if="loading" class="muted" role="status">正在加载证据…</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-if="images.length" class="shots">
      <button
        type="button"
        v-for="(file, index) in images"
        :key="file.key"
        :aria-label="(failed.has(file.key) ? '重新加载 ' : '预览 ') + file.name"
        :title="file.name"
        @click="
          failed.has(file.key) ? failed.delete(file.key) : (active = index)
        "
      >
        <span class="thumb">
          <span v-if="failed.has(file.key)" class="missing"
            ><ImageOff :size="17" />加载失败，点击重试</span
          >
          <template v-else>
            <img
              :src="src(file)"
              :alt="file.name"
              loading="lazy"
              @error="failed.add(file.key)"
            />
            <Maximize2 class="expand" :size="22" aria-hidden="true" />
          </template>
        </span>
        <span class="caption">{{ file.name }}</span>
      </button>
    </div>
    <a
      v-for="file in attachments"
      :key="file.key"
      class="evidence-attachment"
      :href="src(file)"
      :download="file.name"
    >
      <FileText :size="16" /><span>{{ file.name }}</span
      ><Download :size="15" />下载
    </a>
    <p v-if="description && (!editable || files.length)" class="notes">
      {{ description }}
    </p>
    <details v-if="editable && files.length" class="evidence-edit">
      <summary>编辑证据说明及路径</summary>
      <textarea v-model="notes" rows="4" aria-label="证据说明及路径"></textarea>
      <small>编辑文字不会删除原始执行证据。</small>
    </details>
    <label class="field" v-else-if="editable && !loading">
      <textarea
        v-model="notes"
        aria-label="相关证据"
        placeholder="填写证据说明"
        rows="2"
      ></textarea>
    </label>
    <p
      v-else-if="!files.length && !description && !loading && !error"
      class="muted"
    >
      暂无证据
    </p>
  </section>
  <Teleport to="body">
    <Modal
      v-if="current"
      class="evidence-viewer"
      title="证据图片"
      :subtitle="current.name"
      @close="active = -1"
      @keydown.left.prevent="move(-1)"
      @keydown.right.prevent="move(1)"
    >
      <div class="picture">
        <img
          v-if="!failed.has(current.key)"
          :key="current.key"
          :src="src(current)"
          :alt="current.name"
          @error="failed.add(current.key)"
        />
        <button
          v-else
          class="btn"
          type="button"
          @click="failed.delete(current.key)"
        >
          图片加载失败，点击重试
        </button>
      </div>
      <footer class="modal-foot">
        <div class="pager" v-if="images.length > 1">
          <button
            type="button"
            class="icon-btn"
            aria-label="上一张"
            @click="move(-1)"
          >
            <ChevronLeft :size="18" />
          </button>
          <span aria-live="polite">{{ active + 1 }} / {{ images.length }}</span>
          <button
            type="button"
            class="icon-btn"
            aria-label="下一张"
            @click="move(1)"
          >
            <ChevronRight :size="18" />
          </button>
        </div>
        <a
          :href="src(current)"
          class="btn small"
          target="_blank"
          rel="noopener noreferrer"
          ><ExternalLink :size="14" />查看原图</a
        >
        <a
          :href="src(current) + '?download=true'"
          class="btn small"
          :download="current.name"
          ><Download :size="14" />下载</a
        >
      </footer>
    </Modal>
  </Teleport>
</template>
<style scoped>
.evidence {
  display: grid;
  gap: 10px;
  min-width: 0;
  line-height: 1.5;
  font-size: 14px;
}
.evidence header,
.packs,
.pager,
.missing,
.evidence-attachment {
  display: flex;
  align-items: center;
  gap: 8px;
}
.evidence header,
.packs {
  flex-wrap: wrap;
}
.evidence header span,
.evidence-edit,
.evidence-edit small {
  color: var(--secondary);
  font-size: 13px;
}
.packs {
  margin-left: auto;
}
.shots {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(155px, 100%), 1fr));
  gap: 10px;
}
.shots button {
  text-align: left;
  min-width: 0;
  border-radius: 8px;
  overflow: hidden;
  border: 1px solid var(--line);
  background: white;
}
.shots button:is(:hover, :focus-visible) {
  border-color: var(--accent);
  color: var(--accent);
}
.thumb {
  aspect-ratio: 16/10;
  display: grid;
  place-items: center;
  position: relative;
  background: #f2f5fa;
  cursor: zoom-in;
}
.thumb img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.expand {
  position: absolute;
  right: 5px;
  bottom: 5px;
  background: #182944bf;
  color: white;
  padding: 4px;
  border-radius: 5px;
}
.missing {
  font-size: 12px;
  color: var(--secondary);
  cursor: pointer;
}
.caption {
  display: block;
  padding: 6px 8px;
  font-size: 12px;
  line-height: 18px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.evidence-attachment {
  background: var(--ground);
  border-radius: 7px;
  padding: 9px 10px;
  font-size: 13px;
}
.evidence-attachment span {
  margin-right: auto;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.evidence-attachment svg {
  flex-shrink: 0;
}
.evidence p {
  margin: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.evidence-edit summary {
  cursor: pointer;
}
.evidence-edit textarea {
  width: 100%;
  margin-top: 8px;
  resize: vertical;
}
.modal.evidence-viewer {
  width: min(1240px, 96vw);
  max-height: 96dvh;
}
.evidence-viewer .picture {
  min-height: 130px;
  display: grid;
  place-items: center;
  background: #edf0f5;
}
.picture img {
  display: block;
  max-width: 100%;
  max-height: calc(96dvh - 176px);
  object-fit: contain;
}
.evidence-viewer footer {
  gap: 8px;
  flex-wrap: wrap;
}
.pager {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  margin-right: auto;
}
@media (max-width: 540px) {
  .shots {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .evidence-viewer footer {
    padding: 10px;
    gap: 5px;
  }
  .evidence-viewer .btn {
    padding-inline: 7px;
  }
  .pager {
    gap: 2px;
  }
}
</style>
