<script setup lang="ts">
import { ref } from "vue";
import { Upload } from "lucide-vue-next";
import Modal from "./Modal.vue";
import type { WorkflowSkill } from "./catalog";
const props = defineProps<{ upload: (file: File, skillId?: number) => Promise<WorkflowSkill>; skill?: WorkflowSkill }>();
const emit = defineEmits<{ close: []; uploaded: [skill: WorkflowSkill] }>();
const file = ref<File>(), busy = ref(false), error = ref("");
function choose(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0];
  error.value = "";
}
async function submit() {
  if (!file.value || busy.value) return;
  if (file.value.size > 12 * 1024 * 1024) { error.value = "请选择 12 MB 以内的文件"; return; }
  busy.value = true;
  try { emit("uploaded", await props.upload(file.value, props.skill?.id)); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}
</script>
<template>
  <Modal :title="skill ? '更新 Skill' : '上传 Skill'" @close="!busy && emit('close')">
    <form @submit.prevent="submit">
      <div class="modal-body form-body">
        <p v-if="skill">正在更新 <strong>{{ skill.name }}</strong>。新文件将替换当前版本，并更新执行器和提测单的 Skill 配置。</p>
        <p v-if="skill" class="muted">{{ skill.builtin ? "请在 SKILL.md 中保留内置 Skill 的 name。" : "如需改名，请先修改 SKILL.md 中的 name，再上传修改后的文件。" }}</p>
        <label class="field">工作流文件
          <input type="file" accept=".zip,.md" required :disabled="busy" @change="choose" />
          <small>有脚本或模板时请选择完整 ZIP，入口为 SKILL.md。纯文字工作流可直接上传 Markdown。单文件最大 12 MB。</small>
          <small>SKILL.md 可声明 run_mode（managed 平台托管、hybrid 混合、skill 自主），并通过 stage_skills 为各阶段指定包内子技能路径。默认混合模式。</small>
          <small>自定义 Skill 可用 capabilities.session_reuse 和 capabilities.partial_repair 声明复用与修复能力。上传时校验声明及文件。</small>
          <small v-if="!skill">上传同名 Skill 会替换当前版本，并同步关联配置。</small>
        </label>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </div>
      <footer class="modal-foot">
        <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
        <button class="btn primary" :disabled="busy || !file"><Upload :size="15" />{{ busy ? "上传中…" : skill ? "更新" : "上传" }}</button>
      </footer>
    </form>
  </Modal>
</template>
