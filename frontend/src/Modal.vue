<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from "vue";
import { X } from "lucide-vue-next";
defineProps<{ title: string; subtitle?: string; wide?: boolean; drawer?: boolean }>();
const emit = defineEmits<{ close: [] }>();
const dialog = ref<HTMLDialogElement>();
let previous: HTMLElement | null = null;
onMounted(() => {
  previous = document.activeElement as HTMLElement;
  dialog.value?.showModal();
});
onBeforeUnmount(() => {
  dialog.value?.close();
  previous?.focus({ preventScroll: true });
});
function outside(e: MouseEvent) {
  if (e.target !== dialog.value) return;
  const r = dialog.value!.getBoundingClientRect();
  if (
    e.clientX < r.left ||
    e.clientX > r.right ||
    e.clientY < r.top ||
    e.clientY > r.bottom
  )
    emit("close");
}
</script>
<template>
  <dialog
    ref="dialog"
    class="modal"
    :class="{ wide, 'modal-drawer': drawer }"
    :aria-label="title"
    @cancel.prevent="emit('close')"
    @click="outside"
  >
    <header class="modal-head">
      <div class="modal-title">
        <h2>{{ title }}</h2>
        <p v-if="subtitle" class="muted">{{ subtitle }}</p>
      </div>
      <button
        class="icon-btn"
        type="button"
        aria-label="关闭"
        @click="emit('close')"
      >
        <X :size="19" />
      </button>
    </header>
    <slot />
  </dialog>
</template>

<style scoped>
.modal.modal-drawer {
  position:fixed; inset:0 0 0 auto; margin:0;
  width:min(100%, 540px); max-width:none; height:100%; height:100dvh; max-height:none;
  border:0; border-radius:0; overflow:hidden; overscroll-behavior:contain;
}
.modal-drawer[open] { display:flex; flex-direction:column; }
.modal-drawer .modal-head { flex:none; }
.modal-drawer::backdrop { background:#19243d45; backdrop-filter:none; }
.modal-title { min-width:0; }
.modal-title p { margin:4px 0 0; font-size:13px; overflow-wrap:anywhere; }
:global(html:has(.modal-drawer[open])) { overflow:hidden; scrollbar-gutter:stable; }
@media (prefers-reduced-motion: no-preference) {
  .modal-drawer[open] { animation: drawer-enter 180ms ease-out; }
}
@keyframes drawer-enter { from { transform:translateX(100%); } }
</style>
