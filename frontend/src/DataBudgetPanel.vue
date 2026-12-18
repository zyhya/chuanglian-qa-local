<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import { api } from "./api";

type Item = { id:string; case:string; key:string; mode:string; maximum:number|null; inventory?:{required:number; found:number} };
type Operation = { id:string; item:string; request_key:string; reserved:number; created:number|null;
  verified:number|null; state:string; started:number; updated:number };
type Plan = { id:string; attempt:string; items:Item[]; ceiling:number|null; state:string; created:number;
  reviewer:string|null; reviewed:number|null; operations:Operation[];
  observations:{item:string; required:number; found:number; checked:number}[] };
type Response = { automaticLimit:number; allocated:number; plans:Plan[] };
const props = defineProps<{ ticketId:number; demo?:boolean; readOnly?:boolean }>();
const data = ref<Response|null>(null);
const error = ref("");
const amounts = ref<Record<string,number>>({});
const busy = ref(false);
const reconciliation = ref<Record<string,{created:number; verified:number; note:string}>>({});
function beginReconcile(op:Operation) {
  reconciliation.value[op.id] = {created:op.created ?? 0, verified:op.verified ?? 0, note:""};
}
async function saveReconcile(plan:Plan, op:Operation) {
  const form=reconciliation.value[op.id];
  if(!form || !Number.isInteger(form.created) || !Number.isInteger(form.verified) || form.verified<0 ||
    form.created<form.verified || form.created>op.reserved || !form.note.trim()) {
    error.value="请核对数量并填写业务回查依据"; return;
  }
  if(!window.confirm("确认已在业务系统核实本次写入结果？")) return;
  busy.value=true;
  try {
    await api("tickets/"+props.ticketId+"/data-budgets/"+plan.id+"/operations/"+op.id+"/reconcile","POST",form);
    delete reconciliation.value[op.id]; await refresh();
  } catch(e) {error.value=(e as Error).message;}
  finally {busy.value=false;}
}
let timer: ReturnType<typeof setInterval>|undefined;
let generation = 0;
async function refresh() {
  if (props.demo) {
    const stored=localStorage.getItem("demo-budget:"+props.ticketId);
    const state=stored === "approved" || stored === "deferred" ? stored : "pending";
    data.value={automaticLimit:100,allocated:0,plans:[{id:"demo",attempt:"示例",created:Date.now(),
      state,ceiling:state==="approved" ? 200 : null,reviewer:null,reviewed:null,operations:[],observations:[],
      items:[{id:"DEMO-001:leads",case:"DEMO-001",key:"leads",mode:"select_or_create",maximum:200,
        inventory:{required:1000,found:800}}]}]};
    amounts.value.demo=200;
    return;
  }
  const token = ++generation;
  try {
    const result:Response = await api("tickets/"+props.ticketId+"/data-budgets");
    if (token !== generation) return;
    data.value = result; error.value = "";
    for (const p of result.plans) if (!(p.id in amounts.value))
      amounts.value[p.id] = p.items.reduce((n,i)=>n+(i.maximum ?? 0),0) || result.automaticLimit || 1;
  } catch(e) { if(token===generation) error.value=(e as Error).message; }
}
async function decide(plan:Plan, decision:"approve"|"defer") {
  const ceiling = amounts.value[plan.id];
  if (decision==="approve" && (!Number.isInteger(ceiling) || ceiling<1 || ceiling>1000000)) {
    error.value="请输入 1 至 1000000 的整数"; return;
  }
  if (!window.confirm(decision==="approve" ? "批准本计划最多新增 "+ceiling+" 条数据？" : "暂缓本次数据创建？")) return;
  if(props.demo) {
    localStorage.setItem("demo-budget:"+props.ticketId,decision==="approve" ? "approved" : "deferred");
    await refresh(); return;
  }
  busy.value=true;
  try {
    await api("tickets/"+props.ticketId+"/data-budgets/"+plan.id+"/decision","POST",
      {decision, ...(decision==="approve" ? {ceiling} : {})});
    await refresh();
  } catch(e) { error.value=(e as Error).message; }
  finally { busy.value=false; }
}
const label:Record<string,string>={pending:"待确认",approved:"已批准 / 执行中",deferred:"已暂缓",finished:"准备结束",
  interrupted:"已中断，需核对已提交数量", submitted:"已提交",unknown:"结果待核实",reconcile:"待完成回查",verified:"已回查"};
function time(value:number|null){return value ? new Date(value).toLocaleString("zh-CN",{hour12:false}) : "—";}
onMounted(()=>{void refresh(); timer=setInterval(()=>{if(data.value?.plans.some(p=>p.state==="pending"||p.state==="approved")) void refresh();},5000);});
onUnmounted(()=>{generation++;if(timer)clearInterval(timer);});
watch(()=>props.ticketId,()=>{generation++;data.value=null;amounts.value={};void refresh();});
</script>

<template>
  <section v-if="data?.plans.length || error" class="ticket-card budget-panel">
    <div class="budget-head"><h2>数据创建计划与流水</h2><button class="btn small" type="button" @click="refresh">刷新</button></div>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <template v-if="data">
      <p v-if="demo" class="muted">示例数据，操作仅在本机演示。</p>
      <p class="muted">自动批准上限 {{ data.automaticLimit }} 条 · 本单已使用或预留 {{ data.allocated }} 条。数量按受控写入账本统计。</p>
      <details v-for="plan in data.plans" :key="plan.id" :open="plan.state==='pending' || plan.state==='approved'">
        <summary>{{ time(plan.created) }} · {{ label[plan.state] }} · {{ plan.items.length }} 项 · 上限 {{ plan.ceiling ?? '待确认' }}</summary>
        <div class="budget-table"><table><thead><tr><th>用例 / 数据项</th><th>准备方式</th><th>已核验已有</th><th>预计新增上限</th></tr></thead>
          <tbody><tr v-for="item in plan.items" :key="item.id"><td>{{ item.id }}</td>
            <td>{{ item.mode==='create' ? '创建专用数据' : '查找后补齐' }}</td><td>{{ item.inventory?.found ?? '待核验' }}</td><td>{{ item.maximum ?? '待确认' }}</td></tr></tbody>
        </table></div>
        <p v-for="obs in plan.observations" :key="obs.item" class="muted">
          {{ obs.item }} · 已核验 {{ obs.found }} / {{ obs.required }} · {{ time(obs.checked) }}
        </p>
        <div v-if="plan.state==='pending' && !readOnly" class="budget-actions">
          <label>本次批准新增上限 <input v-model.number="amounts[plan.id]" type="number" min="1" max="1000000"></label>
          <button class="btn primary small" :disabled="busy" @click="decide(plan,'approve')">批准新增</button>
          <button class="btn small" :disabled="busy" @click="decide(plan,'defer')">暂缓</button>
        </div>
        <p v-if="plan.reviewer" class="muted">确认账号 {{ plan.reviewer }} · {{ time(plan.reviewed) }}</p>
        <p v-if="!plan.operations.length" class="muted">尚无受控写入记录。</p>
        <div v-else class="budget-table"><table><thead><tr><th>时间</th><th>数据项</th><th>预留</th><th>已创建</th><th>已回查</th><th>状态</th><th>操作</th></tr></thead>
          <tbody><tr v-for="op in plan.operations" :key="op.id"><td>{{ time(op.started) }}</td><td>{{ op.item }}</td>
            <td>{{ op.reserved }}</td><td>{{ op.created ?? '待核实' }}</td><td>{{ op.verified ?? '待核实' }}</td><td>{{ label[op.state] }}</td>
            <td><button v-if="!readOnly && (plan.state==='finished' || plan.state==='interrupted') && op.state!=='verified'"
              class="btn small" @click="beginReconcile(op)">人工回查</button></td></tr></tbody>
        </table></div>
        <template v-for="op in plan.operations" :key="'form-'+op.id">
          <form v-if="reconciliation[op.id]" class="budget-actions" @submit.prevent="saveReconcile(plan,op)">
            <label>实际创建 <input type="number" v-model.number="reconciliation[op.id].created" min="0" :max="op.reserved"></label>
            <label>已回查 <input type="number" v-model.number="reconciliation[op.id].verified" min="0" :max="op.reserved"></label>
            <label>业务回查依据 <input v-model="reconciliation[op.id].note" maxlength="2000" placeholder="填写核对来源和结果"></label>
            <button class="btn primary small" :disabled="busy">保存回查</button>
            <button type="button" class="btn small" @click="delete reconciliation[op.id]">取消</button>
          </form>
        </template>
      </details>
    </template>
  </section>
</template>
<style scoped>
.budget-head,.budget-actions {display:flex; align-items:center; gap:12px; flex-wrap:wrap}
.budget-head {justify-content:space-between}
details {border-top:1px solid var(--line);padding:12px 0}
summary {cursor:pointer;font-weight:600}
.budget-table {overflow:auto;margin:12px 0}
table {border-collapse:collapse;width:100%;text-align:left}
th,td {padding:8px;border-bottom:1px solid var(--line);white-space:nowrap}
input {width:110px;padding:6px;border:1px solid var(--line);border-radius:6px}
</style>
