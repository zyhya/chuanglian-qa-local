<script setup lang="ts">
import type { BlockExplanation } from "./blockReasons";

defineProps<{ explanation: BlockExplanation; showOriginal?: boolean }>();
</script>

<template>
  <div class="block-explanation">
    <p>{{ explanation.summary }}</p>
    <p v-if="explanation.next" class="block-next"><strong>怎么继续</strong> {{ explanation.next }}</p>
    <details v-if="showOriginal && explanation.original">
      <summary>查看执行原文</summary>
      <p>{{ explanation.original }}</p>
    </details>
  </div>
</template>

<style scoped>
.block-explanation { min-width: 0; overflow-wrap: anywhere; }
.block-explanation p { margin: 0; white-space: pre-wrap; }
.block-explanation p + p, .block-explanation details { margin-top: 3px; }
.block-next strong { color: var(--muted); font-weight: 600; }
.block-explanation summary { cursor: pointer; color: var(--muted); }
.block-explanation details p { margin-top: 4px; }
</style>
