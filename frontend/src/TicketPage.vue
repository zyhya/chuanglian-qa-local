<script setup lang="ts">
import { ArrowLeft } from "lucide-vue-next";
defineProps<{ title: string }>();
const emit = defineEmits<{ close: [] }>();
</script>

<template>
  <section class="ticket-page">
    <header>
      <button type="button" @click="emit('close')"><ArrowLeft :size="16" />返回列表</button>
      <h2>{{ title }}</h2>
      <slot name="context" />
    </header>
    <slot />
  </section>
</template>

<style scoped>
.ticket-page { width: 100%; max-width: 1160px; margin: 0 auto; }
header, button { display: flex; align-items: center; }
header { gap: 16px; margin-bottom: 18px; flex-wrap: wrap; }
button { gap: 6px; font-size: 14px; color: var(--secondary); min-height: 36px; padding: 0; }
button:hover { color: var(--accent); }
h2 { font-size: 24px; line-height: 1.15; border-left: 1px solid var(--line); padding-left: 16px; }
@media (max-width: 640px) {
  header { gap: 4px 12px; margin-bottom: 12px; }
  h2 { font-size: 21px; padding-left: 12px; }
}
</style>
