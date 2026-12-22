<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api } from "./api";
import { createUuid } from "./uuid";
import BlockReason from "./BlockReason.vue";
import { explainBlockReason } from "./blockReasons";
import type { Ticket, Counts, DataPreparation, DataPreparationRow, DataPreparationState } from "./tickets";

const props = defineProps<{ ticketId: number; scope?: Ticket["preparationScope"]; counts?: Counts; suite?: Ticket["resultSuite"]; summary: DataPreparation; demoRows?: DataPreparationRow[] }>();
const emit = defineEmits<{ retried: [] }>();
const drafts = ref<Record<string,string>>({});
const saved = ref("");
const saving = ref(false);
const retrying = ref("");
const demoKey = (code:string) => "demo-prep:" + props.ticketId + ":" + code;
function note(row:DataPreparationRow) {
  return props.demoRows ? localStorage.getItem(demoKey(row.code)) || "" : row.supplement || "";
}
watch(() => props.ticketId, () => { drafts.value = {}; saved.value = ""; rows.value = []; });
async function importText(event: Event, code: string) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  input.value = "";
  const ticket = props.ticketId;
  try {
    if (file.size > 32000 || !/\.(txt|md|csv)$/i.test(file.name)) throw new Error("请选择 32 KB 以内的 TXT、MD 或 CSV 文件");
    const text = new TextDecoder("utf-8", {fatal:true}).decode(await file.arrayBuffer());
    if (props.ticketId !== ticket) return;
    const next = [drafts.value[code], text].filter(Boolean).join("\n");
    if (next.length > 8000) throw new Error("合计超过 8000 字，请摘录关键内容或填写资料链接");
    drafts.value[code] = next;
    saved.value = "";
  } catch (err) { window.alert(err instanceof TypeError ? "请使用 UTF-8 编码的文本文件" : (err as Error).message); }
}
async function save(row:DataPreparationRow) {
  const value = drafts.value[row.code]?.trim();
  if (!value || saving.value) return;
  saving.value = true;
  saved.value = "";
  try {
    if (props.demoRows) localStorage.setItem(demoKey(row.code),value);
    else await api("tickets/" + props.ticketId + "/data-preparation/" + encodeURIComponent(row.code),"PUT",{note:value});
    row.supplement = value;
    saved.value = row.code;
  } catch (e) { window.alert((e as Error).message); }
  finally { saving.value = false; }
}
async function retry(row: DataPreparationRow) {
  if (retrying.value) return;
  if (!window.confirm("仅重新准备并执行 " + row.code + "，不会重跑其他已完成的用例。继续吗？")) return;
  retrying.value = row.code;
  saved.value = "";
  try {
    if (props.demoRows) {
      row.state = "ready";
      row.reason = "示例：单独补跑完成，同模块其他用例结果保持不变。";
      feedback.value = row.code + " 已单独补跑完成。";
    } else {
      await api("tickets/" + props.ticketId + "/data-preparation/" + encodeURIComponent(row.code) + "/retry",
        "POST", {requestId: createUuid()});
      feedback.value = row.code + " 已提交单独补跑，仅处理这一条用例。";
      emit("retried");
    }
    refresh.value++;
  } catch (e) {
    feedback.value = (e as Error).message;
  } finally {
    retrying.value = "";
  }
}
async function retrySelected() {
  const codes = [...new Set(selected.value)];
  if (!codes.length || retrying.value) return;
  if (!window.confirm("分别为选中的 " + codes.length + " 条阻塞用例创建补跑批次？每条独立执行，不会重跑其他已就绪或已完成用例。")) return;
  retrying.value = "__bulk__";
  saved.value = "";
  try {
    if (props.demoRows) {
      for (const row of rows.value) if (codes.includes(row.code)) {
        row.state = "ready";
        row.reason = "示例：单独补跑完成，其他用例结果保持不变。";
      }
    } else {
      await api("tickets/" + props.ticketId + "/data-preparation/retry", "POST",
        {requestId: createUuid(), codes});
      emit("retried");
    }
    feedback.value = "已为 " + codes.length + " 条阻塞用例分别提交单独补跑。";
    selected.value = [];
    refresh.value++;
  } catch (e) {
    feedback.value = (e as Error).message;
  } finally {
    retrying.value = "";
  }
}
const selected = ref<string[]>([]);
const bulk = ref("");
const perCode = ref(false);
const replace = ref(false);
const feedback = ref("");
const refresh = ref(0);
watch(() => props.ticketId, () => { selected.value=[]; bulk.value=""; feedback.value=""; replace.value=false; });
async function selectAll() {
  const ticket=props.ticketId;
  saving.value=true;
  try {
    const ids:string[]=[];
    if (props.demoRows) ids.push(...props.demoRows.filter(r=>r.state==="blocked").map(r=>r.code));
    else for (let i=1; i<=Math.ceil(props.summary.blocked/30); i++) {
      const result=await api("tickets/"+ticket+"/data-preparation?state=blocked&size=30&page="+i);
      ids.push(...result.items.map((r:DataPreparationRow)=>r.code));
    }
    if(ticket===props.ticketId && new Set(ids).size===props.summary.blocked) selected.value=ids;
    else feedback.value="待补充范围已变化，请重新选择";
  } catch(e) { feedback.value=(e as Error).message; }
  finally { saving.value=false; }
}
async function saveBulk(){
  const notes:Record<string,string>=Object.create(null);
  feedback.value="";
  try {
    if (perCode.value) {
      for(const line of bulk.value.trim().split(/\r?\n/)) {
        if(!line.trim()) continue;
        const match=line.match(/^([^\t,，]+)[\t,，](.+)$/);
        if(!match || !match[1].trim() || !match[2].trim()) throw Error("每行填写用例编号和资料，中间用制表符或逗号分隔");
        const code=match[1].trim();
        if(notes[code]) throw Error("编号重复："+code);
        notes[code]=match[2].trim();
      }
    } else for(const code of selected.value) notes[code]=bulk.value.trim();
    const codes=Object.keys(notes);
    if(!codes.length || codes.length>1000 || Object.values(notes).some(v=>!v || v.length>8000)) throw Error("请选择 1 至 1000 条用例，每条资料限 1 至 8000 字");
    if(!window.confirm((replace.value?"覆盖":"追加")+" "+codes.length+" 条用例的补充资料？"+codes.slice(0,5).join("、")+(codes.length>5?"…":""))) return;
    saving.value=true;
    if(props.demoRows){
      const allowed=new Set(props.demoRows.filter(r=>r.state==="blocked").map(r=>r.code));
      if(codes.some(k=>!allowed.has(k))) throw Error("包含非待补充编号，请核对");
      const changes=codes.map(k=>[demoKey(k),[replace.value?"":localStorage.getItem(demoKey(k)),notes[k]].filter(Boolean).join("\n")]);
      if(changes.some(([,v])=>v.length>8000)) throw Error("追加后资料超过 8000 字");
      for(const [k,v] of changes) localStorage.setItem(k,v);
    } else await api("tickets/"+props.ticketId+"/data-preparation","PUT",{notes,replace:replace.value});
    for(const k of codes) delete drafts.value[k];
    saved.value=""; selected.value=[]; bulk.value=""; replace.value=false; refresh.value++;
    feedback.value="已保存 "+codes.length+" 条资料。下次准备对应数据时读取，未自动开始执行。";
  } catch(e){feedback.value=(e as Error).message;}
  finally{saving.value=false;}
}
const labels: Record<DataPreparationState, string> = {blocked: "待补充", preparing: "准备中", ready: "已就绪"};
const states = ["blocked", "preparing", "ready"] as const;
const show = ref(false);
const state = ref<DataPreparationState>(states.find(key => props.summary[key]) ?? "blocked");
const page = ref(1);
const size = 12;
const rows = ref<DataPreparationRow[]>([]);
const total = computed(() => props.summary[state.value]);
const pages = computed(() => Math.max(1, Math.ceil(total.value / size)));
const error = ref("");
const loading = ref(false);
watch([state, pages], ([next, max], [previous]) => { page.value = next === previous ? Math.min(page.value, max) : 1; });
watch([show, state, page, refresh, () => props.ticketId, () => props.summary.blocked, () => props.summary.preparing, () => props.summary.ready, () => props.demoRows],
  async ([open, filter, current], _old, cleanup) => {
  if (!open) return;
  error.value = "";
  if (props.demoRows) {
    rows.value = props.demoRows.filter(row => row.state === filter).slice((current - 1) * size, current * size);
    return;
  }
  const controller = new AbortController();
  cleanup(() => controller.abort());
  rows.value = [];
  loading.value = true;
  try {
    const result = await api(`tickets/${props.ticketId}/data-preparation?state=${filter}&page=${current}&size=${size}`,
      "GET", undefined, controller.signal);
    if (!controller.signal.aborted) rows.value = result.items;
  } catch (err) {
    if (!controller.signal.aborted) error.value = (err as Error).message;
  } finally {
    if (!controller.signal.aborted) loading.value = false;
  }
});
</script>

<template>
  <section class="ticket-card data-preparation" aria-labelledby="data-preparation-title">
    <h2 id="data-preparation-title">测试数据准备</h2>
    <p class="muted">
      <template v-if="scope">{{ suite === 'smoke' ? '本轮冒烟' : '本批' }}共 {{ scope.total }} 条，</template>
      需要准备数据 {{ summary.blocked + summary.ready + summary.preparing }} 条
    </p>
    <div class="data-counts">
      <span v-for="key in states" :key="key" class="badge" :class="key === 'ready' ? 'passed' : key === 'blocked' ? 'blocked' : 'running'">
        {{ labels[key] }} {{ summary[key] }} 条
      </span>
      <span v-if="scope" class="badge">无需准备 {{ scope.exempt.length }} 条</span>
    </div>
    <details v-if="scope?.exempt.length">
      <summary>查看无需准备数据的用例</summary>
      <p class="muted">{{ scope.exempt.join('、') }}</p>
    </details>
    <div v-if="scope && counts && counts.total === scope.total" class="execution-summary">
      <strong>{{ suite === 'smoke' ? '冒烟' : '本批' }}执行结果</strong>
      <span>通过 {{ counts.passed }} 条 · 未通过 {{ counts.failed }} 条 · 阻塞 {{ counts.blocked }} 条 · 待执行 {{ counts.pending }} 条</span>
      <p v-if="scope.otherBlocked.length && counts.blocked === summary.blocked + scope.otherBlocked.length">
        阻塞中有 {{ summary.blocked }} 条待补数据，另有 {{ scope.otherBlocked.length }} 条在执行时阻塞（{{ scope.otherBlocked.slice(0, 8).join('、') }}{{ scope.otherBlocked.length > 8 ? '等' : '' }}）。
      </p>
    </div>
    <details @toggle="show = ($event.currentTarget as HTMLDetailsElement).open">
      <summary>查看用例的数据准备情况</summary>
      <label class="field">准备状态
        <select v-model="state">
          <option v-for="key in states" :key="key" :value="key">{{ labels[key] }}（{{ summary[key] }}）</option>
        </select>
      </label>
      <details v-if="state==='blocked' && total" class="bulk">
        <summary>批量补充资料</summary>
        <div class="actions">
          <label><input type="radio" v-model="perCode" :value="false">多条共用</label>
          <label><input type="radio" v-model="perCode" :value="true">按编号粘贴</label>
        </div>
        <div v-if="!perCode" class="actions">
          <button type="button" class="btn small" @click="selected=[...new Set([...selected,...rows.map(r=>r.code)])]">选择本页</button>
          <button type="button" class="btn small" :disabled="saving" @click="selectAll">选择全部待补充（{{ total }}）</button>
          <button type="button" class="text-btn" @click="selected=[]">清空选择</button>
          <span>已选 {{ selected.length }} 条</span>
        </div>
        <p v-else>从 Excel 复制两列，每行填写用例编号和资料。按粘贴的编号保存，无需勾选。</p>
        <textarea v-model="bulk" rows="4" aria-label="批量资料" :placeholder="perCode?'AA-001，渠道入口和样本条件':'填写共用资料或链接。请勿填写账号密码、令牌和个人信息。'"></textarea>
        <div class="actions">
          <label><input type="checkbox" v-model="replace">覆盖已有资料（默认追加）</label>
          <button class="btn small primary" type="button" :disabled="saving || !bulk.trim() || (!perCode && !selected.length)" @click="saveBulk">批量保存</button>
        </div>
        <p role="status">{{ feedback }}</p>
      </details>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-else-if="loading" class="muted" role="status">正在读取数据准备情况…</p>
      <p v-else-if="!rows.length" class="muted">当前状态暂无用例。</p>
      <ul v-else>
        <li v-if="state === 'blocked' && !perCode" class="retry-selection">
          <button type="button" class="btn small primary" :disabled="!selected.length || Boolean(retrying)"
            @click="retrySelected">批量单独重试（{{ selected.length }}）</button>
          <span class="muted">每条创建独立的补跑批次，不会重跑同模块其他用例。</span>
        </li>
        <li v-for="row in rows" :key="row.code">
          <input v-if="row.state==='blocked' && !perCode" type="checkbox" v-model="selected" :value="row.code" :aria-label="'选择 '+row.code">
          <code>{{ row.code }}</code> {{ row.title }}
          <BlockReason v-if="row.state === 'blocked'" class="data-block-note" :explanation="explainBlockReason(row.reason)" show-original />
          <p v-else-if="row.reason" class="muted">{{ row.reason }}</p>
          <button v-if="row.state === 'blocked'" type="button" class="btn small"
            :disabled="Boolean(retrying) || saving" :aria-label="'单独重试 ' + row.code" @click="retry(row)">
            {{ retrying === row.code ? "提交中…" : "单独重试此条" }}
          </button>
          <details v-if="row.state === 'blocked'" class="supplement" @toggle="drafts[row.code] ??= note(row)">
            <summary>{{ note(row) ? '查看或修改补充资料' : '补充资料' }}</summary>
            <p>填写样本条件、操作入口或资料链接。请勿提交密码、令牌或个人信息。</p>
            <label>导入文本（TXT、MD、CSV）<input type="file" accept=".txt,.md,.csv" @change="importText($event, row.code)" /></label>
            <textarea v-model="drafts[row.code]" :aria-label="row.code + ' 补充资料'" maxlength="8000" rows="4" @input="saved = ''"></textarea>
            <button type="button" class="btn small primary" :disabled="saving || !drafts[row.code]?.trim()" @click="save(row)">保存资料</button>
            <span v-if="saved === row.code" role="status">{{ demoRows ? ' 已保存到本机示例' : ' 已保存，下次准备该用例时读取，仍需重新核验。' }}</span>
          </details>
        </li>
      </ul>
      <div v-if="pages > 1" class="pagination">
        <span>第 {{ page }} / {{ pages }} 页</span>
        <button class="btn small" type="button" :disabled="page <= 1 || loading" @click="page--">上一页</button>
        <button class="btn small" type="button" :disabled="page >= pages || loading" @click="page++">下一页</button>
      </div>
    </details>
  </section>
</template>

<style scoped>
.supplement { margin-top: 8px; }
.supplement summary { color: var(--primary); font-weight: 600; }
.supplement textarea { display:block; width:100%; max-width:700px; margin:8px 0; font:inherit; resize:vertical; }
.bulk { border:1px solid var(--line); padding:12px; border-radius:8px; margin:8px 0; }
.bulk textarea { width:100%; font:inherit; margin:8px 0; }
.bulk .actions { display:flex; align-items:center; flex-wrap:wrap; gap:12px; margin-top:10px; }
.execution-summary { margin: 12px 0; padding: 10px 0; border-block: 1px solid var(--line); line-height: 1.8; }
.execution-summary strong { margin-right: 14px; }
.execution-summary p { margin: 0; }
.data-counts { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0; }
.data-preparation summary { cursor: pointer; }
.data-preparation details .field { margin: 14px 0; max-width: 210px; }
.data-preparation ul { list-style: none; margin: 0; padding: 0; }
.data-preparation li { padding: 10px 0; border-bottom: 1px solid var(--line); }
.data-preparation li p { margin: 4px 0 0; }
.data-block-note { margin-top: 4px; color: var(--secondary); }
.data-preparation li > .btn { margin-top: 8px; }
.retry-selection { display:flex; align-items:center; flex-wrap:wrap; gap:8px 12px; }
.retry-selection .btn { margin-top:0; }
</style>
