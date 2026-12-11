<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { terminalNames } from "./catalog";
import { authNames, type Auth } from "./materials";
import { testTypes, type Space } from "./tickets";
import type { RegressionInput, RegressionOptions } from "./regression";
import { createUuid } from "./uuid";
import PreflightPanel from "./PreflightPanel.vue";

const props = defineProps<{ options: RegressionOptions; version:string; space: Space }>();
const emit = defineEmits<{error:[string]}>();
const o = props.options;
const version = ref(props.version);
const agent = ref(o.agents.find(a=>a.id===o.agentId)?.id);
const ids = ref(o.originals.map(e=>o.environments.find(a=>a.id===e.id)?.id));
const selected = computed(()=>ids.value.map(id=>o.environments.find(e=>e.id===id)));
const envs = computed(()=>o.environments.filter(e=>ids.value.includes(e.id)));
const changed = computed(()=>selected.value.some((e,i)=>!e || e.id!==o.originals[i].id || e.entry!==o.originals[i].entry));
const databases = ref(changed.value ? [] : o.databaseIds.filter(id=>o.databases.some(d=>d.id===id)));
const auth = ref<Auth["type"]|"">(""), header=ref(""), username=ref(""), secret=ref("");
const api = computed(()=>o.kind==="api" || o.kind==="stress" || (o.kind==="mixed" && !!o.requiresAuth));
const target = computed(()=>selected.value.find(e=>e && !["miniapp","native"].includes(e.terminal??""))?.entry);
const needAuth = computed(()=>api.value && (changed.value || target.value!==o.target || !o.canReuseAuth));
const confirmed=ref(false), withoutSmoke=ref(false), confirmStress=ref(false);
const checks=ref<InstanceType<typeof PreflightPanel>>();
let requestId = createUuid();
watch(ids,()=>{
  databases.value=[];
  auth.value=""; username.value=""; secret.value=""; header.value="";
  confirmStress.value=false;
},{deep:true});
watch([ids,agent,version,databases,auth,header,username,secret],()=>{
  confirmed.value=false; requestId=createUuid();
},{deep:true});

async function prepare(): Promise<RegressionInput | undefined> {
  if (!version.value.trim() || !agent.value) throw Error("请填写版本并选择可用执行器。");
  if (envs.value.length!==o.originals.length || selected.value.some(e=>!e))
    throw Error("请逐一选择可用且不重复的终端环境。");
  if (api.value && !target.value) throw Error("请确认接口目标。");
  let apiAuth:Auth|undefined;
  if (needAuth.value) {
    if (!auth.value) throw Error("请为本次回归选择鉴权方式。");
    apiAuth={type:auth.value};
    if (auth.value==="header") {
      if (!header.value.trim()) throw Error("请填写请求头名称。");
      apiAuth.header=header.value.trim();
    }
    if (props.space==="team" && auth.value!=="none") {
      if (!secret.value.trim() || (auth.value==="basic" && !username.value.trim())) throw Error("请填写完整的鉴权凭据。");
      if (auth.value==="basic") apiAuth.username=username.value.trim();
      apiAuth.secret=secret.value;
    }
  }
  if (!confirmed.value || (!o.smoke && !withoutSmoke.value) || (o.kind==="stress" && !confirmStress.value))
    throw Error("请确认下方的执行范围及目标环境。");
  if (!await checks.value?.check(true)) return;
  return {requestId,revision:o.revision,version:version.value.trim(),agentId:agent.value,
    environmentIds:selected.value.map(e=>e!.id),databaseIds:databases.value,apiAuth,
    confirmed:confirmed.value,withoutSmoke:withoutSmoke.value,confirmStress:confirmStress.value};
}
defineExpose({prepare});
</script>
<template>
  <div class="reg-config">
    <p>{{ o.product }} · {{ o.kind==='mixed' ? '历史混合测试' : testTypes[o.kind] }} · {{ space==='demo' ? '模拟执行' : '生成独立回归单' }}</p>
    <div class="metrics">
      <span>全部用例<b>{{o.total}}</b></span><span>先跑冒烟<b>{{o.smoke}}</b></span>
      <span>剩余回归<b>{{o.total-o.smoke-o.manual}}</b></span><span>人工用例<b>{{o.manual}}</b></span>
    </div>
    <p>冒烟通过或人工验收后继续其余用例，人工用例单列，不自动执行。</p>
    <div class="form-grid">
      <label class="field">提测版本<input v-model.trim="version" maxlength="80" list="reg-versions" required /></label>
      <datalist id="reg-versions"><option v-for="v in o.versions" :key="v" :value="v"/></datalist>
      <label class="field">执行器<select v-model="agent" required>
        <option :value="undefined" disabled>请选择可用执行器</option>
        <option v-for="a in o.agents" :key="a.id" :value="a.id">{{a.name}}</option>
      </select></label>
    </div>
    <div v-for="(original,i) in o.originals" :key="original.id">
      <label class="field">{{ terminalNames[original.terminal || ""] || original.terminal }} · 原终端 {{ original.name }}
        <select v-model="ids[i]" required>
          <option :value="undefined" disabled>请选择同类型终端</option>
          <option v-for="e in o.environments.filter(e=>e.terminal===original.terminal)" :key="e.id" :value="e.id"
            :disabled="ids.includes(e.id) && ids[i]!==e.id">{{e.name}} · {{e.environment}}</option>
        </select>
      </label>
      <p v-if="selected[i]" class="target">{{selected[i]?.entry}} · {{selected[i]?.roles?.join('、') || (space==='demo' ? '模拟账号' : (selected[i]?.testLoginCount || 0)+' 个环境账号')}}</p>
    </div>
    <div v-if="o.databases.length">
      <strong>只读数据库回查（可选）</strong>
      <p v-if="changed">环境已切换，请核对数据库归属后再选择。</p>
      <label class="choice" v-for="d in o.databases" :key="d.id">
        <input type="checkbox" :value="d.id" v-model="databases"/>{{d.name}} · {{d.engine}} / {{d.database}}
      </label>
    </div>
    <template v-if="needAuth">
      <label class="field">本次接口鉴权<select v-model="auth" required>
        <option value="" disabled>请选择鉴权方式</option>
        <option v-for="(name,k) in authNames" :key="k" :value="k">{{name}}</option>
      </select></label>
      <label v-if="auth==='header'" class="field">请求头名称<input v-model.trim="header" maxlength="100"/></label>
      <p v-if="space==='demo'">示例使用模拟凭据，无需填写真实密钥。</p>
      <template v-else-if="auth && auth!=='none'">
        <label v-if="auth==='basic'" class="field">鉴权用户名<input v-model.trim="username" autocomplete="off"/></label>
        <label class="field">{{auth==='basic'?'鉴权密码':auth==='cookie'?'Cookie 值':auth==='header'?'请求头值':'访问令牌'}}
          <input v-model="secret" type="password" autocomplete="new-password" maxlength="8192" placeholder="仅用于本次回归"/>
        </label>
      </template>
    </template>
    <p v-else-if="api">接口目标未变，沿用原单鉴权。</p>
    <PreflightPanel v-if="agent && envs.length===o.originals.length" ref="checks" :space="space"
      :project-id="o.projectId" :product-id="o.productId" :agent-id="agent" :environments="envs"
      message-feedback @validation-error="emit('error',$event)" />
    <label v-if="!o.smoke" class="choice"><input type="checkbox" v-model="withoutSmoke"/>没有自动化冒烟用例，确认直接执行全部自动化用例。</label>
    <label v-if="o.stress" class="choice"><input type="checkbox" v-model="confirmStress"/>确认压测 {{target}}，每场景 {{o.stress.concurrency}} 并发，共 {{o.stress.requests}} 次请求。</label>
    <label class="choice"><input type="checkbox" v-model="confirmed"/>已核对目标环境、账号角色与数据库，允许按用例执行新增、修改等业务操作。</label>
  </div>
</template>
<style scoped>
.reg-config {display:grid;grid-template-columns:minmax(0,1fr);gap:13px;font-size:14px;overflow-wrap:anywhere;}
.reg-config p {color:var(--muted);font-size:13px;margin:0}
.metrics {display:grid;grid-template-columns:repeat(4,1fr);background:var(--ground);border-radius:10px;padding:12px 4px;}
.metrics span {display:grid;gap:4px;text-align:center;color:var(--muted);font-size:13px;}
.metrics b {font-size:20px;color:var(--ink)}
.reg-config .choice {display:flex;align-items:flex-start;gap:9px;margin:5px 0;cursor:pointer;}
.choice input {flex:none;width:16px;height:16px;accent-color:var(--accent);margin:3px 0;}
.reg-config .target {margin-top:5px;color:var(--secondary);}
.reg-config :deep(.quality-check) {margin-top:0;}
@media(max-width:560px){.form-grid{grid-template-columns:minmax(0,1fr)}.metrics span{font-size:12px}}
</style>
