import {
  type Fields,
  type Status,
  type Ticket,
  type Counts,
  type RunEvent,
} from "./tickets";
import { executionFor, sampleNames, type Catalog } from "./catalog";

import { resumeTime, demoAwaitingStart, demoDefinitions } from "./quality";
import { demoDataPreparationTime, demoPreflightTime, demoSchedule, demoWait, type DemoJob } from "./demoQueue";
import { demoCases, demoExecutionBlock, demoDesignRuns, demoPreparation, setDemoDesignStarts } from "./demoDossier";

const examples = [
  ["订单中心", "订单退款流程回归", "v2.8.0", "林然"],
  ["用户中心", "登录态续期与权限校验", "v3.1.2", "陈序"],
  ["商品服务", "商品批量上架校验", "v1.9.0", "周宁"],
  ["运营后台", "运营看板筛选与导出", "v2.4.1", "许言"],
  ["消息服务", "站内信已读状态同步", "v1.6.3", "苏禾"],
  ["支付网关", "支付回调幂等性回归", "v3.2.0", "陆青"],
  ["订单中心", "订单明细与金额核对", "v2.7.2", "林然"],
  ["商品服务", "库存同步接口冒烟", "v1.8.4", "周宁"],
];
// Allocate once so an existing browser's product and environment IDs stay intact.
export function prepareDemoExamples(catalog: Catalog) {
  if (catalog.demoExamples) { prepareInventory(catalog); return; }
  const bindings: NonNullable<Catalog["demoExamples"]> = {};
  let productId = Math.max(0, ...catalog.products.map(p => p.id));
  let environmentId = Math.max(0, ...catalog.environments.map(e => e.id));
  for (const [index, name] of sampleNames.entries()) {
    const project = catalog.projects.find(p => p.id === index + 1);
    if (!project) continue;
    const productName = name + "示例产品";
    let product = catalog.products.find(p => p.projectId === project.id && p.name === productName);
    if (!product) {
      product = { id: ++productId, projectId: project.id, name: productName, enabled: project.enabled,
        versions: [...new Set(examples.filter(e => e[0] === name).map(e => e[2]))] };
      catalog.products.push(product);
    }
    let env = catalog.environments.find(e => e.productId === product.id && e.name === "示例 Web 测试端");
    if (!env) {
      env = { id: ++environmentId, productId: product.id, name: "示例 Web 测试端", enabled: product.enabled,
        terminal: "web", environment: "示例测试环境", entry: "https://qa.example.test/" };
      catalog.environments.push(env);
    }
    bindings[project.id] = { productId: product.id, environmentId: env.id };
  }
  catalog.demoExamples = bindings;
  prepareInventory(catalog);
}
function prepareInventory(catalog: Catalog) {
  const project = catalog.projects.find(p=>p.id===sampleNames.indexOf("商品服务")+1);
  if (!project || catalog.demoInventoryId !== undefined) return;
  const existing = catalog.products.find(p => p.projectId===project.id && p.name==="库存中心示例产品");
  const id = existing?.id ?? Math.max(0,...catalog.products.map(p=>p.id))+1;
  if (!existing) catalog.products.push({id, projectId:project.id, name:"库存中心示例产品", enabled:true, versions:["v1.0"]});
  if (!catalog.environments.some(e=>e.productId===id))
    catalog.environments.push({id:Math.max(0,...catalog.environments.map(e=>e.id))+1, productId:id,
      enabled:true,name:"库存查询 Web 测试端",terminal:"web",environment:"示例测试环境",entry:"https://inventory.example.test/"});
  catalog.demoInventoryId=id;
}
export function completeSampleTicket(ticket: Ticket, catalog: Catalog) {
  if (ticket.id < 100 || ticket.id > 130 || !ticket.projectId) return ticket;
  const binding = catalog.demoExamples?.[ticket.projectId];
  if (!binding || (ticket.productId && ticket.productId !== binding.productId)) return ticket;
  const env = catalog.environments.find(e => e.id === binding.environmentId && e.productId === binding.productId);
  const product = catalog.products.find(p => p.id === binding.productId && p.projectId === ticket.projectId);
  if (product && env) Object.assign(ticket, { productId: product.id, product: product.name,
    environmentIds: [env.id], testEnvironments: [env], target: env.entry });
  if (ticket.kind !== "ui") {
    ticket.apiDocUrl ||= "https://qa.example.test/docs";
    ticket.apiAuth ||= {type: "none"};
  }
  return ticket;
}
export function demoCounts(status: Status): Counts {
  return {
    total: 3,
    passed: status === "passed" ? 3 : 2,
    failed: status === "failed" ? 1 : 0,
    blocked: status === "blocked" ? 1 : 0,
    pending: 0,
  };
}
export type FailureDetail = {case_id: string; title: string; steps: string; expected: string; actual: string; evidence: string};
export function demoFailure(t: Ticket): FailureDetail {
  const goods = t.title.includes("商品批量上架");
  const id = "DEMO-" + t.id;
  if (t.title.includes("登录态")) return {
    case_id: "DEMO-003", title: "续期后回查账号身份和角色",
    steps: `进入${t.project}示例 Web 环境，使用普通用户 ${id} 登录，记录当前角色。续期后重新进入个人中心，按账号核对身份和角色。`,
    expected: "续期后的账号和角色与登录时一致。", actual: "续期后个人中心显示的角色发生变化。",
    evidence: `模拟回查日志：${id}，原角色=普通用户，续期后角色=管理员。`,
  };
  return {case_id: "DEMO-003", title: goods ? "商品批量上架后逐条回查" : "业务结果回查",
    steps: goods ? `进入${t.project}示例 Web 端，以运营员身份选中商品 ${id}-A 和 ${id}-B，批量上架，再按商品编号逐条回查。`
      : `进入${t.project}示例测试环境，以测试员身份打开记录 ${id}，提交“确认”，刷新后按编号回查状态。`,
    expected: goods ? "两件商品均显示「已上架」。" : "刷新后记录状态为「已确认」。",
    actual: goods ? `${id}-A 已上架，${id}-B 仍为待上架。` : `${id} 刷新后仍为「待确认」。`,
    evidence: goods ? `模拟回查日志：${id}-A=已上架，${id}-B=待上架。` : `模拟回查日志：${id}，提交后状态=待确认。`};
}
export function demoHistory(
  created: number,
  status: Status,
  updated: number,
): RunEvent[] {
  const items = [{ at: created, text: "示例提测单已进入队列" }];
  if (status !== "queued")
    items.push({
      at: Math.min(created + 3500, updated),
      text: "示例执行器已领取任务，开始模拟冒烟测试",
    });
  if (["passed", "failed", "blocked"].includes(status))
    items.push({
      at: updated,
      text:
        status === "blocked"
          ? "示例任务受阻，测试账号缺少所需权限"
          : "已生成示例测试报告",
    });
  return items;
}
function finishDemo(ticket: Ticket): Ticket {
  const { status, created, updated } = ticket;
  const done = ["passed", "failed", "blocked"].includes(status);
  return {
    ...ticket,
    events: demoHistory(created, status, updated),
    result: done
      ? {
          counts: demoCounts(status),
          note:
            status === "failed"
              ? "示例用例「业务结果回查」的实际值与预期不一致。"
              : status === "blocked"
                ? "示例账号缺少验证所需的业务权限。"
                : "示例用例全部通过。",
          files: status === "blocked" ? [] : ["html", "json"],
        }
      : undefined,
  };
}
export function seedTickets(anchor: number, catalog: Catalog): Ticket[] {
  const execution = executionFor(catalog);
  const base = new Date(anchor);
  const daily = [2, 5, 3, 6, 4, 7, 4];
  const result: Ticket[] = [];
  const projectNames = new Map(catalog.projects.map(p => [p.id, p.name]));
  let seq = 0;
  for (let day = 0; day < daily.length; day++) {
    for (let n = 0; n < daily[day]; n++, seq++) {
      const [project, title, version, owner] =
        examples[(31 - 1 - seq) % examples.length];
      const projectId = sampleNames.indexOf(project) + 1;
      const date = new Date(base);
      date.setDate(base.getDate() - 6 + day);
      date.setHours(0, 0, 0, 0);
      const elapsed =
        day === 6 ? Math.max(1, base.getTime() - date.getTime()) : 16 * 3600000;
      const created =
        date.getTime() + Math.floor((elapsed * (n + 1)) / (daily[day] + 1));
      const status: Status =
        day === 6
          ? (["passed", "failed", "queued", "running"] as Status[])[n]
          : seq % 11 === 2
            ? "failed"
            : seq === 23
              ? "blocked"
              : "passed";
      const updated = Math.min(
        anchor,
        created + (status === "queued" ? 0 : 85000),
      );
      result.push(
        finishDemo({
          id: 100 + seq,
          resultSuite: seq === 2 ? "smoke" : undefined,
          project: projectNames.get(projectId) ?? project,
          projectId,
          agentId: execution.agentId,
          execution,
          title,
          version,
          owner,
          created,
          updated,
          status,
          target: "https://qa.example.test/",
          requirements: "",
          kind: seq % 3 ? "ui" : "api",
          suite: seq % 3 ? "regression" : "smoke",
          scope: "覆盖核心正向流程、边界输入和操作后的业务数据回查。",
          events: [],
        }),
      );
    }
  }
  return result.reverse().map(t => completeSampleTicket(t, catalog));
}
export function newDemo(fields: Fields, id: number, now: number): Ticket {
  return {
    ...fields,
    id,
    status: "queued",
    created: now,
    updated: now,
    events: demoHistory(now, "queued", now),
    simulation: true,
    qualityReview: true,
  };
}
export function advanceDemo(ticket: Ticket, now: number, reviewStart?: number, executionStart?: number, executionEnd?: number): Ticket {
  if (!ticket.simulation) return ticket;
  const awaiting = ticket.qualityReview ? demoAwaitingStart(ticket) : 0;
  if (awaiting) return {
    ...ticket, status: "blocked", updated: awaiting, reviewPreflightState: "awaiting_start",
    result: { note: "两轮用例评审已通过，等待开发交付并开始测试。", files: [], awaitingQA: true },
  };
  const started = ticket.continuedAt ? ticket.continuedAt - (ticket.pausedElapsed ?? 0) : ticket.retryAt ?? ticket.created;
  if (ticket.sourceTicketId && ticket.regression) {
    const start = executionStart ?? started;
    const age = now - start;
    const status:Status = age < 0 ? "queued" : age < 4500 ? "running" : "passed";
    const result = finishDemo({...ticket,status,updated:status==="passed" ? start+4500 : Math.max(start,started)});
    const count = ticket.regression.total-ticket.regression.manual;
    if (result.result) result.result.counts = {total:count,passed:count,failed:0,blocked:0,pending:0};
    const smoke = ticket.regression.smoke;
    result.events = [...ticket.events,
      ...(smoke ? [{at:start,text:"冒烟测试"}] : []),
      ...(count>smoke ? [{at:start+(smoke?1800:0),text:"完整回归测试"}] : []),
      {at:start+3900,text:"生成测试报告"},{at:start+4500,text:"回归报告已生成"}
    ].filter(e=>e.at<=now);
    return result;
  }
  const age = now - (reviewStart ?? started);
  const approved = ticket.qualityReview ? resumeTime(ticket) : 0;
  const resumed = executionStart ?? (ticket.continuedAt && approved ? Math.max(approved, ticket.continuedAt) : approved);
  function events(status: Status, at: number) {
    const events = demoHistory(started, status, at);
    if (ticket.continuedAt)
      return [...ticket.events, ...events.filter(e => e.text !== "示例提测单已进入队列" && e.at > ticket.continuedAt!)];
    return ticket.retryAt ? [...ticket.events, ...events] : events;
  }
  const reviewBlock = ticket.qualityReview && age >= 3500 ? demoExecutionBlock(ticket) : "";
  if (reviewBlock) {
    return {...ticket, status:"blocked", updated:started+3500,
      events:[...events("running",started+3500),{at:Math.max(started+3500,ticket.continuedAt ?? 0),text:reviewBlock}],
      result:{note:reviewBlock,files:[]}};
  }
  const staged = ticket.designScope === "full" && ticket.suite === "smoke";
  const end = executionEnd ?? (resumed ? resumed + 4500 : started + 12500);
  const status: Status = resumed ? (now < end ? "running" : "passed") :
    age < 3500 ? "queued" : age < 12500 ? "running" : "passed";
  const row = finishDemo({
    ...ticket,
    status,
    updated:
      status === "passed" ? end : resumed ?? started + (status === "queued" ? 0 : 3500),
  });
  if (ticket.qualityReview && row.result?.counts) {
    if (staged) {
      const elapsed = now - row.updated;
      row.designSupplementStatus = elapsed < 600 ? "queued" : elapsed < 3000 ? "running" : "passed";
      row.resultSuite = "smoke";
      row.result.note = "示例冒烟批次已通过。";
    }
    const count = demoDefinitions(staged ? {...row, designSupplementStatus: null} : row).length;
    row.result.counts = {total:count,passed:count,failed:0,blocked:0,pending:0};
  }
  row.events = events(status, row.updated);
  if (row.designSupplementStatus) {
    row.events = [
      ...row.events.filter(event => !event.text.includes("完整回归测试")),
      {at:row.updated,text:"冒烟批次结束，剩余用例补充与评审已排队"},
      ...(row.designSupplementStatus !== "queued" ? [{at:row.updated+600,text:"补充剩余用例并评审"}] : []),
      ...(row.designSupplementStatus === "passed" ? [{at:row.updated+3000,text:"已完成全量用例设计及评审"}] : []),
    ];
  }
  return row;
}

export function advanceDemoQueue(tickets: Ticket[], now: number, catalog: Catalog): Ticket[] {
  const simulations = tickets.map(t => {
    const reviewed = resumeTime(t);
    return reviewed && t.status === "blocked" && t.result?.awaitingQA
      ? { ...t, simulation: true, qualityReview: true } : t;
  });
  const jobs: DemoJob[] = [];
  for (const t of simulations) {
    if (t.qualityReview && demoAwaitingStart(t)) continue;
    const product = catalog.products.find(p => p.id === t.productId);
    const driver = t.execution?.pageDriver ?? catalog.skills.find(s => s.id === t.execution?.skillId)?.pageDriver;
    const desktop = driver !== "playwright";
    const base = {id:t.id, product: t.productId ? "product:"+t.productId : "project:"+t.projectId,
      group:product?.executionGroup ?? ""};
    const review = { ...base, desktop:desktop && Boolean(t.prototypeUrl || t.requirements), business:false };
    for (const r of demoDesignRuns(t)) {
      if (r.status === "blocked" && !r.elapsed) continue;
      jobs.push({...review, batch:r.id, ready:(r.continuedAt ?? r.created)+1200,
        duration:Math.max(1, (r.elapsed && r.status === "blocked" ? r.elapsed : 6000-(r.elapsed ?? 0))-1200)});
    }
    if (!t.simulation) continue;
    const ready = t.retryAt ?? t.created;
    const approved = t.sourceTicketId ? ready : t.qualityReview ? resumeTime(t) : 0;
    if (!approved) jobs.push({...review, batch:0, ready, duration:3500});
    if (!demoExecutionBlock(t, false)) jobs.push({...base, batch:0, business:true, afterReview:!approved,
      desktop:desktop && (t.kind === "ui" || t.kind === "mixed"),
      ready: Math.max(ready, t.sourceTicketId ? ready : approved ? approved + demoPreflightTime : 0, t.continuedAt ?? 0),
      duration:(approved ? 4500 : 9000) + (!t.sourceTicketId ? demoDataPreparationTime : 0)});
  }
  const slots = demoSchedule(jobs);
  setDemoDesignStarts(new Map(slots.filter(s => s.batch).map(s => [s.id+"/"+s.batch,s.start])));
  const active = slots.filter(s => s.start <= now && s.end > now);
  return simulations.map(t => {
    const mine = slots.filter(s => s.id === t.id);
    const review = mine.find(s => !s.batch && !s.business);
    const business = mine.find(s => s.business);
    const current = mine.find(s => s.ready <= now && s.end > now);
    const readyBusiness = business && business.ready <= now ? business : undefined;
    const row = advanceDemo(t, now, review?.start, readyBusiness?.start, readyBusiness?.end);
    if (t.qualityReview && !t.sourceTicketId && business) {
      const checked = review?.end ?? resumeTime(t);
      if (checked) {
        const reviewAndExecution = [
          { at: review?.start ?? checked, text: "开始模拟需求及用例评审" },
          { at: checked, text: "两轮用例评审已通过，开始模拟执行前检查。" },
          { at: checked + demoPreflightTime, text: "示例执行前检查通过，已接续原批次。" },
          { at: business.start, text: "开始模拟测试数据准备" },
          { at: business.start + demoDataPreparationTime, text: "开始模拟业务测试" },
        ].filter(event => event.at <= now);
        row.events = [...row.events.filter(event => event.text !== "示例执行器已领取任务，开始模拟冒烟测试"),
          ...reviewAndExecution].sort((a, b) => a.at - b.at);
        if (now >= checked && now < checked + demoPreflightTime) {
          return { ...row, status: "blocked" as const, updated: checked, reviewPreflightState: "checking" as const,
            result: { note: "两轮用例评审已通过，正在模拟执行前检查。", files: [], awaitingQA: true } };
        }
      }
      if (now >= business.start) {
        const preparing = now < business.start + demoDataPreparationTime;
        const progress = Math.min(1, (now - business.start) / demoDataPreparationTime);
        const records = demoPreparation(t, progress);
        if (records.length) {
          const automatic = demoCases(t).filter(c => !c.manual);
          const smoke = automatic.filter(c => c.smoke);
          const batch = smoke.length ? smoke : automatic;
          const planned = new Set(records.map(r => r.code));
          row.preparationScope = {total: batch.length, exempt: batch.filter(c => !planned.has(c.id)).map(c => c.id), otherBlocked: []};
          row.demoDataPreparation = records;
          row.dataPreparation = {preparing: 0, ready: 0, blocked: 0};
          for (const record of records) row.dataPreparation[record.state]++;
          if (preparing) return {...row, status: "running", dispatch: {phase: "测试数据准备", reason: "", blocker: null}};
          if (row.result?.counts && row.dataPreparation.blocked) {
            row.status = "blocked";
            row.result.note = "示例冒烟有用例缺少准备条件。";
            row.result.counts.blocked += row.dataPreparation.blocked;
            row.result.counts.passed -= row.dataPreparation.blocked;
          }
        }
      }
    }
    if (!current) return row;
    const phase = current.business ? "业务测试" : "需求及用例评审";
    const earlier = slots.filter(s => s.business && s.start > now && (s.ready < current.ready || s.ready === current.ready && s.id < current.id));
    const wait = now < current.start ? demoWait(current,active,earlier) : {reason:"",blocker:null};
    return {...row, status: current.batch ? row.status : now < current.start ? "queued" : "running",
      dispatch:{phase,...wait}};
  });
}
