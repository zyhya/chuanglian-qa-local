import { availableAgents, executionFor, type Catalog, type Entry } from "./catalog";
import { demoCaseBook, demoExecutionBlock, demoReviewBook } from "./demoDossier";
import { newDemo } from "./demo";
import { demoReview } from "./quality";
import type { Auth, DatabaseSummary } from "./materials";
import type { Ticket } from "./tickets";

export type RegressionOptions = {
  revision: string; total: number; smoke: number; manual: number;
  projectId: number; productId: number; product: string; kind: Ticket["kind"];
  agentId: number; target: string; requiresAuth:boolean; canReuseAuth:boolean; stress?: Ticket["stress"];
  originals: Entry[]; environments: (Entry & {roles?: string[]})[];
  agents: {id:number;name:string}[]; versions: string[];
  databases: DatabaseSummary[]; databaseIds: number[];
};
export type RegressionInput = {
  requestId: string; revision: string; version: string; agentId: number;
  environmentIds: number[]; databaseIds: number[]; apiAuth?: Auth;
  confirmed: boolean; withoutSmoke: boolean; confirmStress: boolean;
};

export function demoRegressionOptions(t: Ticket, catalog: Catalog): RegressionOptions | {reason:string} {
  const product = catalog.products.find(p => p.enabled && p.id === t.productId);
  const project = catalog.projects.find(p => p.enabled && p.id === t.projectId);
  if (!product || !project || !t.testEnvironments?.length)
    return {reason:"原单未关联可用的产品终端。"};
  if (t.designScope === "full" && t.suite === "smoke" && t.designSupplementStatus !== "passed")
    return {reason:"请等待冒烟后的全量用例补充及评审完成。"};
  const cases = demoCaseBook(t).cases;
  const auto = cases.filter(c => !c.manual);
  const reason = demoExecutionBlock(t) || (!auto.length ? "尚无可自动执行的用例。" :
    demoReview(t).cases.some(r => r.decision !== "approved") ? "请先完成用例评审。" : "");
  if (reason) return {reason};
  const environments = catalog.environments.filter(e => e.enabled && e.productId === product.id);
  const agents = availableAgents(catalog);
  return {
    revision: JSON.stringify([t.id, t.updated, cases.map(c => c.definition),environments,agents.map(a=>a.id)]),
    total: cases.length, manual: cases.length-auto.length, smoke: auto.filter(c => c.smoke).length,
    projectId: project.id, productId: product.id, product: product.name, kind:t.kind,
    requiresAuth:!!t.apiAuth, canReuseAuth:!!t.apiAuth && !t.sourceTicketId, agentId: t.agentId ?? t.execution?.agentId ?? 0, target:t.target, stress:t.stress,
    originals:t.testEnvironments, environments, agents, versions:product.versions ?? [],
    databases: (project.databases ?? []).filter(d=>d.enabled), databaseIds:t.databases?.map(d=>d.id) ?? [],
  };
}

export function demoRegression(t: Ticket, catalog: Catalog, input: RegressionInput, id: number) {
  const o = demoRegressionOptions(t,catalog);
  if ("reason" in o || o.revision !== input.revision || demoReviewBook(t).active)
    throw Error("来源单或环境已变化，请刷新后再试。");
  const envs = input.environmentIds.map((eid,i) => {
    const env = o.environments.find(e=>e.id===eid && e.terminal===o.originals[i].terminal);
    if (!env) throw Error("请为每个终端选择可用环境。");
    return env;
  });
  const row = newDemo({
    projectId:o.projectId, productId:o.productId, project:t.project, product:o.product, kind:t.kind,
    version:input.version, title:t.title.replace(/ · 回归测试$/, "").slice(0,93)+" · 回归测试",
    agentId:input.agentId, suite:"regression", owner:t.owner, scope:t.scope, stress:t.stress, requirements:"",
    environmentIds:input.environmentIds, testEnvironments:envs,
    target:envs.find(e=>!["native","miniapp"].includes(e.terminal ?? ""))?.entry ?? "",
    apiAuth:input.apiAuth ? {type:input.apiAuth.type,header:input.apiAuth.header} : t.apiAuth && {type:t.apiAuth.type,header:t.apiAuth.header},
  },id,Date.now());
  row.simulationKey=input.requestId;
  row.submissionType="regression";
  row.sourceTicketId=t.id;
  row.regression={total:o.total,smoke:o.smoke,manual:o.manual};
  row.execution=executionFor(catalog,input.agentId);
  row.databases=o.databases.filter(d=>input.databaseIds.includes(d.id)).map(({id,name,engine,database})=>({id,name,engine,database}));
  row.inheritedCases=demoCaseBook(t).cases.map(({id,smoke,manual,definition})=>({id,smoke,manual,definition}));
  row.inheritedReview=demoReviewBook(t).reviews[0];
  row.events=[{at:row.created,text:"已沿用原单评审，等待回归执行"}];
  return row;
}
