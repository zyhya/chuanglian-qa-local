<script setup lang="ts">
import { Paperclip, X } from "lucide-vue-next";
import { fileSize, type Role, type Attachment, type Upload } from "./materials";
const props = defineProps<{
  role: Role;
  retained: Attachment[];
  uploads: Upload[];
  label: string;
  draftFiles?: Attachment[];
  draftFileHref?: (id: string) => string;
}>();
const emit = defineEmits<{
  add: [File[]];
  removeOld: [string];
  removeNew: [Upload];
  removeDraft: [string];
}>();
function files(event: Event) {
  const input = event.target as HTMLInputElement;
  emit("add", Array.from(input.files ?? []));
  input.value = "";
}
</script>
<template>
  <div class="attachment-picker">
    <label class="upload-label"
      ><Paperclip :size="15" />{{ label
      }}<input type="file" multiple :aria-label="label" @change="files"
    /></label>
    <ul
      v-if="
        retained.some((a) => a.role === role) ||
        draftFiles?.some((a) => a.role === role) ||
        uploads.some((a) => a.role === role)
      "
    >
      <li v-for="a in retained.filter((a) => a.role === role)" :key="a.id">
        <span>{{ a.name }}</span
        ><small>{{ fileSize(a.size) }}</small
        ><button
          type="button"
          class="icon-btn"
          :aria-label="'移除 ' + a.name"
          @click="emit('removeOld', a.id)"
        >
          <X :size="14" />
        </button>
      </li>
      <li v-for="file in (draftFiles ?? []).filter(a => a.role === role)" :key="file.id">
        <a :href="draftFileHref?.(file.id)" download>{{ file.name }}</a>
        <small>{{ fileSize(file.size) }}</small>
        <button type="button" class="icon-btn" :aria-label="'移除 ' + file.name"
          @click="emit('removeDraft', file.id)"><X :size="14" /></button>
      </li>
      <li v-for="(u, i) in uploads.filter((a) => a.role === role)" :key="i">
        <span>{{ u.file.name }}</span
        ><small>{{ fileSize(u.file.size) }}</small
        ><button
          type="button"
          class="icon-btn"
          :aria-label="'移除 ' + u.file.name"
          @click="emit('removeNew', u)"
        >
          <X :size="14" />
        </button>
      </li>
    </ul>
  </div>
</template>
