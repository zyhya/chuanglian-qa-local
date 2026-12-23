<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { ImagePlus, Trash2 } from "lucide-vue-next";
import Modal from "./Modal.vue";
import { createManualIssue } from "./quality";
import { createUuid } from "./uuid";
import type { Case } from "./casework";
import type { Space, Ticket } from "./tickets";

const props = defineProps<{ space: Space; ticket: Ticket; caseRow: Case }>();
const emit = defineEmits<{ close: []; created: [notice: string] }>();
const MAX_IMAGES = 4;
const MAX_IMAGE = 5 * 1024 * 1024;
const MAX_TOTAL = 10 * 1024 * 1024;
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"];

type DraftImage = { file: File; url: string; name: string };
function value(v: unknown): string {
  if (Array.isArray(v)) return v.map(value).filter(Boolean).join("\n");
  return v == null ? "" : String(v);
}

const form = ref({
  title: value(props.caseRow.definition["用例标题"]),
  preconditions: value(props.caseRow.definition["前置条件"]),
  steps: value(props.caseRow.definition["操作步骤"]),
  expected: value(props.caseRow.definition["预期结果"]),
  actual: "",
  data: value(props.caseRow.definition["测试数据"]),
  severity: "待评估",
  severityReason: "",
  evidenceNote: "",
});
const images = ref<DraftImage[]>([]);
const error = ref("");
const busy = ref(false);
const requestId = ref(createUuid());
watch(form, () => { requestId.value = createUuid(); }, { deep: true });

function addImages(event: Event) {
  const input = event.target as HTMLInputElement;
  const selected = Array.from(input.files ?? []);
  input.value = "";
  if (!selected.length || busy.value) return;
  error.value = "";
  const next = [...images.value];
  for (const file of selected) {
    if (!IMAGE_TYPES.includes(file.type) && !/\.(png|jpe?g|webp)$/i.test(file.name)) {
      error.value = "截图仅支持 PNG、JPEG 或 WebP 图片。";
      continue;
    }
    if (next.length >= MAX_IMAGES) {
      error.value = `最多上传 ${MAX_IMAGES} 张截图。`;
      break;
    }
    if (!file.size || file.size > MAX_IMAGE) {
      error.value = "每张截图最多 5 MB。";
      continue;
    }
    const total = next.reduce((sum, image) => sum + image.file.size, 0) + file.size;
    if (total > MAX_TOTAL) {
      error.value = "截图合计最多 10 MB。";
      break;
    }
    next.push({ file, url: URL.createObjectURL(file), name: file.name });
  }
  images.value = next;
  requestId.value = createUuid();
}

function removeImage(index: number) {
  const [image] = images.value.splice(index, 1);
  if (image) URL.revokeObjectURL(image.url);
  requestId.value = createUuid();
}

async function submit() {
  if (busy.value) return;
  const data = Object.fromEntries(Object.entries(form.value).map(([key, text]) => [key, text.trim()])) as typeof form.value;
  if (!data.title || !data.steps || !data.expected || !data.actual) {
    error.value = "请补齐缺陷标题、复现步骤、预期结果和实际结果。";
    return;
  }
  if (data.severity !== "待评估" && !data.severityReason) {
    error.value = "填写严重程度后，请补充判定依据。";
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const result = await createManualIssue(
      props.space,
      props.ticket,
      props.caseRow,
      { ...data, requestId: requestId.value },
      images.value.map(image => image.file),
    );
    emit("created", `已登记缺陷 ${result.number}，用例 ${props.caseRow.id} 已标记为未通过，缺陷进入待确认。`);
  } catch (reason) {
    error.value = (reason as Error).message;
  } finally {
    busy.value = false;
  }
}

onBeforeUnmount(() => {
  for (const image of images.value) URL.revokeObjectURL(image.url);
});
</script>

<template>
  <Modal
    title="登记缺陷"
    :subtitle="`${caseRow.id} · ${caseRow.definition['用例标题'] || ''}`"
    wide
    @close="!busy && emit('close')"
  >
    <form @submit.prevent="submit">
      <div class="modal-body form-body manual-defect-form">
        <p class="field-help">
          记录人工测试时发现的问题。提交后用例标记为「未通过」，缺陷进入「待确认」；修复后按用例类型发起自动复测或登记人工复测通过。
        </p>
        <div class="form-grid">
          <label class="field">缺陷标题 <b aria-hidden="true">*</b>
            <input v-model="form.title" required maxlength="300" :disabled="busy" />
          </label>
          <label class="field">严重程度
            <select v-model="form.severity" :disabled="busy">
              <option value="待评估">待评估</option>
              <option value="致命">致命</option>
              <option value="严重">严重</option>
              <option value="一般">一般</option>
              <option value="轻微">轻微</option>
            </select>
          </label>
        </div>
        <label class="field">严重程度判定依据
          <textarea v-model="form.severityReason" maxlength="2000" rows="2" :disabled="busy"
            :required="form.severity !== '待评估'" placeholder="选择非「待评估」等级时，说明影响范围与业务后果" />
        </label>
        <label class="field">前置条件
          <textarea v-model="form.preconditions" maxlength="4000" rows="2" :disabled="busy" />
        </label>
        <label class="field">复现步骤 <b aria-hidden="true">*</b>
          <textarea v-model="form.steps" required maxlength="6000" rows="4" :disabled="busy" />
        </label>
        <div class="form-grid">
          <label class="field">预期结果 <b aria-hidden="true">*</b>
            <textarea v-model="form.expected" required maxlength="4000" rows="3" :disabled="busy" />
          </label>
          <label class="field">实际结果 <b aria-hidden="true">*</b>
            <textarea v-model="form.actual" required maxlength="4000" rows="3" :disabled="busy"
              placeholder="填写实际观察到的错误现象" />
          </label>
        </div>
        <label class="field">测试数据
          <textarea v-model="form.data" maxlength="2000" rows="2" :disabled="busy"
            placeholder="填写本次使用的数据标识；使用真实账号时请隐去密码与令牌" />
        </label>
        <label class="field">证据说明
          <textarea v-model="form.evidenceNote" maxlength="6000" rows="3" :disabled="busy"
            placeholder="填写页面位置、异常提示或日志说明" />
        </label>
        <section class="manual-defect-evidence" aria-label="缺陷截图">
          <div class="manual-defect-evidence-head">
            <div>
              <strong>缺陷截图</strong>
              <small>选填，最多 4 张；每张不超过 5 MB，合计不超过 10 MB。</small>
            </div>
            <label class="btn small upload-label">
              <ImagePlus :size="15" aria-hidden="true" />添加截图
              <input type="file" accept="image/png,image/jpeg,image/webp" multiple :disabled="busy || images.length >= MAX_IMAGES" @change="addImages" />
            </label>
          </div>
          <div v-if="images.length" class="manual-defect-image-list">
            <figure v-for="(image, index) in images" :key="image.url">
              <img :src="image.url" :alt="image.name" />
              <figcaption>{{ image.name }}</figcaption>
              <button type="button" class="icon-btn" :aria-label="'移除截图 ' + image.name" :disabled="busy" @click="removeImage(index)">
                <Trash2 :size="15" />
              </button>
            </figure>
          </div>
          <p v-else class="muted">尚未添加截图。</p>
        </section>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </div>
      <footer class="modal-foot">
        <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
        <button type="submit" class="btn primary" :disabled="busy">{{ busy ? "提交中…" : "保存并登记缺陷" }}</button>
      </footer>
    </form>
  </Modal>
</template>

<style scoped>
.manual-defect-evidence {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 12px;
  background: #f8fafc;
}
.manual-defect-evidence-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.manual-defect-evidence-head strong,
.manual-defect-evidence-head small { display: block; }
.manual-defect-evidence-head small { color: var(--muted); margin-top: 3px; }
.manual-defect-evidence .upload-label input { display: none; }
.manual-defect-image-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 10px;
  margin-top: 12px;
}
.manual-defect-image-list figure {
  position: relative;
  margin: 0;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: white;
  padding: 6px;
}
.manual-defect-image-list img {
  display: block;
  width: 100%;
  height: 96px;
  object-fit: cover;
  border-radius: 4px;
  background: #eef2f7;
}
.manual-defect-image-list figcaption {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  margin-top: 5px;
  padding-right: 28px;
}
.manual-defect-image-list .icon-btn { position: absolute; right: 6px; bottom: 5px; }
</style>
