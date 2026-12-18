<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId } from "vue";
import type { StageSnapshot } from "./tickets";

defineProps<{ snapshot: StageSnapshot; tone?: string }>();
const id = useId();
const trigger = ref<HTMLButtonElement>();
const tip = ref<HTMLElement>();
const open = ref(false);
const position = ref({ left: "0px", top: "0px" });
let hideTimer: number | undefined;

function cancelHide() {
  window.clearTimeout(hideTimer);
}
function hide() {
  cancelHide();
  open.value = false;
  window.removeEventListener("scroll", hide, true);
  window.removeEventListener("resize", hide);
}
function scheduleHide() {
  cancelHide();
  hideTimer = window.setTimeout(hide, 120);
}
async function show() {
  cancelHide();
  open.value = true;
  await nextTick();
  if (!trigger.value || !tip.value) return;
  const anchor = trigger.value.getBoundingClientRect();
  const rect = tip.value.getBoundingClientRect();
  const top = anchor.bottom + 6 + rect.height <= window.innerHeight - 8
    ? anchor.bottom + 6 : Math.max(8, anchor.top - rect.height - 6);
  const left = Math.max(8, Math.min(anchor.left, window.innerWidth - rect.width - 8));
  position.value = { left: left + "px", top: top + "px" };
  window.addEventListener("scroll", hide, true);
  window.addEventListener("resize", hide);
}
onBeforeUnmount(hide);
</script>

<template>
  <button ref="trigger" type="button" :class="tone ? ['badge', 'acceptance-label', tone] : 'stage-label'" :aria-describedby="open ? id : undefined"
    @mouseenter="show" @mouseleave="scheduleHide" @focus="show" @blur="hide"
    @click.stop="show" @keydown.esc.stop="hide"><i v-if="tone" />{{ snapshot.stage }}</button>
  <Teleport to="body">
    <div v-if="open" :id="id" ref="tip" role="tooltip" class="stage-hint" :style="position"
      @mouseenter="cancelHide" @mouseleave="scheduleHide">
      <strong>{{ snapshot.stage }}</strong>
      <span>{{ snapshot.detail }}</span>
    </div>
  </Teleport>
</template>

<style scoped>
.stage-label { padding: 3px 0; font: inherit; color: #584785; text-decoration: underline dotted #aa9fc0;
  text-underline-offset: 4px; cursor: help; white-space: normal; text-align: left; }
.acceptance-label { cursor: help; }
.acceptance-label:hover { text-decoration: underline dotted; text-underline-offset: 3px; }
.acceptance-label.pending { background: #edf0f6; color: #495675; }
.acceptance-label.repair { background: #fce9eb; color: #983642; }
.acceptance-label.review { background: #fff4d9; color: #785312; }
.acceptance-label.blocked { background: #fce9eb; color: #983642; }
.acceptance-label.manual { background: #e9f2ff; color: #23529b; }
.acceptance-label.retested { background: #dff5f1; color: #136454; }
.stage-label:focus-visible, .acceptance-label:focus-visible { outline: 2px solid var(--primary, #7054cf); outline-offset: 3px; }
.stage-hint { position: fixed; z-index: 100; width: max-content; max-width: min(340px, calc(100vw - 16px));
  padding: 10px 13px; border: 1px solid #50495d; border-radius: 8px; color: white; background: #322d3c;
  box-shadow: 0 4px 14px #24183a25; font-size: 13px; line-height: 1.55; overflow-wrap: anywhere; }
.stage-hint strong, .stage-hint span { display: block; }
.stage-hint span { margin-top: 3px; white-space: pre-line; color: #f0edf5; }
</style>
