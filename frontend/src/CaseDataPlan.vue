<script setup lang="ts">
import { Plus, X } from "lucide-vue-next";
import { terminalNames } from "./catalog";
import { dataPlanModes, type DataRequirement } from "./casework";

defineProps<{ readonly?: boolean }>();
const plan = defineModel<DataRequirement[] | undefined>();

function add() {
  plan.value = [...(plan.value ?? []), {
    key: "", mode: "select", condition: "", prepare: "", locate: "", check_fields: [], cleanup: "",
  }];
}

function setFields(item: DataRequirement, event: Event) {
  item.check_fields = [...new Set((event.target as HTMLInputElement).value.split(/[,，、]/).map(v => v.trim()).filter(Boolean))];
}

function setDataset(item: DataRequirement, event: Event) {
  item.dataset = (event.target as HTMLInputElement).value.trim() || undefined;
  if (!item.dataset) {
    item.expected_count = undefined;
    item.share_read_only = undefined;
  }
}

function setApiParams(item: DataRequirement, event: Event) {
  const field = event.target as HTMLTextAreaElement;
  try {
    const value = field.value.trim() ? JSON.parse(field.value) : undefined;
    if (value !== undefined && (!value || Array.isArray(value) || typeof value !== "object" ||
      Object.values(value).some(v => v !== null && !["string", "number", "boolean"].includes(typeof v))))
      throw Error();
    item.api_params = value;
    field.setCustomValidity("");
  } catch {
    field.setCustomValidity("请填写仅含简单字段的 JSON 对象");
    field.reportValidity();
  }
}

function setExpectedCount(item: DataRequirement, event: Event) {
  const field = event.target as HTMLInputElement;
  item.expected_count = field.value ? field.valueAsNumber : undefined;
  if (item.expected_count && !item.check_fields.includes("结果总数")) {
    item.check_fields = [...item.check_fields, "结果总数"];
  }
}
</script>

<template>
  <fieldset class="input-group">
    <legend>测试数据方案</legend>
    <p v-if="!plan?.length" class="muted">{{ plan ? "此用例无需业务数据。" : "既有用例尚未登记数据方案。" }}</p>
    <fieldset v-for="(item, i) in plan" :key="i" class="input-group">
      <legend>{{ item.key || '测试数据' }}</legend>
      <div class="form-grid">
        <label class="field">数据键<input v-model.trim="item.key" :readonly="readonly" required maxlength="64" pattern="[A-Za-z][A-Za-z0-9_\-]*" placeholder="例如 course" /></label>
        <label class="field">准备方式<select v-model="item.mode" :disabled="readonly"><option v-for="(name, mode) in dataPlanModes" :key="mode" :value="mode">{{ name }}</option></select></label>
      </div>
      <label class="field">数据条件<textarea v-model.trim="item.condition" :readonly="readonly" required maxlength="1000" /></label>
      <label class="field">准备步骤<textarea v-model.trim="item.prepare" :readonly="readonly" required maxlength="1000" /></label>
      <label v-if="item.mode === 'select_or_create'" class="field">找不到样本时的创建步骤
        <textarea v-model.trim="item.fallback_create" :readonly="readonly" required maxlength="4000"
          placeholder="填写可用的测试角色、业务入口、输入和创建步骤" />
      </label>
      <label class="field">定位方法<textarea v-model.trim="item.locate" :readonly="readonly" required maxlength="1000" /></label>
      <label class="field">核对字段<input :value="item.check_fields.join('、')" :readonly="readonly" required placeholder="例如 课程名称、授课形式、发布状态" @change="setFields(item, $event)" /></label>
      <label v-if="item.mode !== 'absent'" class="field">接口能力标识
        <input v-model.trim="item.api_capability" :readonly="readonly" maxlength="64"
          placeholder="选填，填写产品已审核能力标识" />
        <small>按产品和测试环境精确匹配；指定后未找到会标记阻塞。</small>
      </label>
      <label v-if="item.api_capability" class="field">接口参数 JSON
        <textarea :value="item.api_params ? JSON.stringify(item.api_params, null, 2) : ''" :readonly="readonly"
          placeholder='例如 {"status":"已分配"}，不要填写凭据' @change="setApiParams(item, $event)" />
      </label>
      <label v-if="item.mode === 'create' || item.mode === 'select_or_create'" class="field">本项最多创建
        <input type="number" min="1" max="1000000" :readonly="readonly" :value="item.max_create"
          @change="item.max_create = ($event.target as HTMLInputElement).value ? ($event.target as HTMLInputElement).valueAsNumber : undefined" />
      </label>
      <label class="field">清理或恢复<textarea v-model.trim="item.cleanup" :readonly="readonly" required maxlength="1000" /></label>
      <div v-if="item.mode === 'select' || item.mode === 'select_or_create'" class="form-grid">
        <label class="field">数据集标识
          <input :value="item.dataset" :readonly="readonly" maxlength="64" pattern="[A-Za-z][A-Za-z0-9_\-]*"
            placeholder="选填，例如 crm-export-boundary" @change="setDataset(item, $event)" />
        </label>
        <label v-if="item.dataset" class="field">应匹配条数
          <input type="number" min="1" :value="item.expected_count" :readonly="readonly"
            placeholder="选填，按筛选范围精确核验" @change="setExpectedCount(item, $event)" />
        </label>
      </div>
      <div v-if="item.mode === 'select' && item.dataset" class="data-terminals">
        <label><input v-model="item.share_read_only" type="checkbox" :disabled="readonly" />同批次只读共享</label>
        <small>勾选前确认用例全程不修改或清理共享样本。</small>
      </div>
      <div class="data-terminals" role="group" aria-label="适用终端">
        <small>指定终端（默认使用本轮第一个环境）</small>
        <label v-for="(label, key) in terminalNames" :key="key">
          <input type="checkbox" :checked="item.terminals?.includes(key)" :disabled="readonly"
            @change="item.terminals = ($event.target as HTMLInputElement).checked ? [...(item.terminals ?? []), key] : item.terminals?.filter(v => v !== key)" /> {{ label }}
        </label>
      </div>
      <button v-if="!readonly" type="button" class="text-btn danger" @click="plan = plan?.filter((_, n) => n !== i)"><X :size="14" />移除数据方案</button>
    </fieldset>
    <div v-if="!readonly" class="data-terminals">
      <button type="button" class="btn small" :disabled="(plan?.length ?? 0) >= 20" @click="add"><Plus :size="15" />添加数据方案</button>
      <button v-if="!plan" type="button" class="text-btn" @click="plan = []">标记无需业务数据</button>
    </div>
  </fieldset>
</template>

<style scoped>
.data-terminals { display:flex; flex-wrap:wrap; align-items:center; gap:8px 14px; }
.data-terminals small { flex-basis:100%; }
.data-terminals label { display:inline-flex; align-items:center; gap:4px; }
.data-terminals input { width:auto; min-height:0; }
</style>
