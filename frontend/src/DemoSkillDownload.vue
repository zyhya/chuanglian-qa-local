<script setup lang="ts">
import { ref, watch } from "vue";
import { Download } from "lucide-vue-next";
import { demoSkillFileId, type WorkflowSkill } from "./catalog";
import { demoFile } from "./materials";
const props = defineProps<{skill: WorkflowSkill}>();
const href = ref(""), error = ref(""), retry = ref(0);
watch([() => demoSkillFileId(props.skill), retry], async ([id], _, cleanup) => {
  let current = true, url = "";
  cleanup(() => {
    current = false;
    if (url) URL.revokeObjectURL(url);
  });
  href.value = error.value = "";
  try {
    const file = await demoFile(id);
    if (current) href.value = url = URL.createObjectURL(file);
  } catch (e) { if (current) error.value = (e as Error).message; }
}, {immediate:true});
</script>
<template>
  <a v-if="href" class="text-btn" :href="href" :download="skill.name + '-r' + skill.id + '.zip'" :aria-label="'下载 ' + skill.name">
    <Download :size="15" />下载 ZIP
  </a>
  <button v-else-if="error" class="text-btn" type="button" @click="retry++">{{ error }} · 重试</button>
  <span v-else role="status">正在读取文件…</span>
</template>
