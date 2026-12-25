import { canManuallyPass, caseResult, manualPassNote, type Case, type CaseBook, type DataRequirement, type ManualCaseTarget, type Outcome, type Review, type ReviewBook, type Run } from "./casework";
import { demoAcceptance, demoManualPass, demoReview, editedDefinitions, frozenDemo, primaryRef, recordDemoReviewedCases, resumeTime, startReviewedDemo, storeDemoBatch, text, token, waitForDemoStart } from "./quality";
import { demoFailure } from "./demo";
import { storeBlobs } from "./materials";
import { formatId, type DataPreparationRow, type ExecutionOptions, type Ticket } from "./tickets";
import { createUuid } from "./uuid";

type DemoManualDecision = { basis: string; action: "pass" | "revoke"; at: number; remark: string };
type Dossier = Pick<ReviewBook, "reviews" | "replies"> & {
  textReplies?: (NonNullable<ReviewBook["textReplies"]>[number] & {submittedAt?: number})[];
  runs: (Run & { continuedAt?: number; elapsed?: number })[];
  manualDecisions?: Record<string, DemoManualDecision>;
  manualOutcomes?: Record<string, Outcome>;
};
export const ticketStorageKey = (id: number) => "chuanglian.qa.demo.dossier.v1." + id;

let designStarts = new Map<string, number>();
export function setDemoDesignStarts(times: Map<string, number>) { designStarts = times; }
function storedDossier(ticket: Ticket): Dossier {
  const saved = localStorage.getItem(ticketStorageKey(ticket.id));
  const data: Dossier = saved ? JSON.parse(saved) : {reviews:[],replies:[],runs:[]};
  for (const reply of data.textReplies ?? []) {
    if (reply.submitted !== undefined) continue;
    const submitted = data.runs.filter(run => run.mode === "design" && run.created >= reply.created)
      .reduce<number | undefined>((at, run) => at === undefined ? run.created : Math.min(at, run.created), undefined);
    reply.submitted = reply.processed || submitted !== undefined;
    reply.submittedAt = submitted;
    reply.revision = 0;
  }
  return data;
}
export function demoDesignRuns(ticket: Ticket) {
  return storedDossier(ticket).runs.filter(r => r.mode === "design");
}
function read(ticket: Ticket, now = Date.now()): Dossier {
  const data = storedDossier(ticket);
  const run = data.runs.find(r => r.mode === "design" && (r.status === "queued" || r.status === "running"));
  if (run) {
    const start = designStarts.get(ticket.id + "/" + run.id) ?? (run.continuedAt ?? run.created) + 1200;
    const started = start - 1200 - (run.elapsed ?? 0);
    const elapsed = now - started;
    if (elapsed >= 6000) {
      const block = design(ticket, data, Math.max(run.continuedAt ?? 0, run.created));
      run.status = block ? "blocked" : "passed";
      run.updated = started + 6000;
      run.note = block || "需求答疑及两轮用例评审已完成。";
      save(ticket, data);
      if (!block && ticket.status === "blocked" && ticket.result?.awaitingQA) {
        waitForDemoStart(ticket, run.updated);
      }
    } else if (elapsed >= 1200 && run.status === "queued") {
      run.status = "running";
      run.updated = Math.max(started + 1200, run.continuedAt ?? 0);
      run.note = "正在评审需求答复和用例。";
      save(ticket, data);
    }
  }
  return data;
}
function save(ticket: Ticket, data: Dossier) {
  localStorage.setItem(ticketStorageKey(ticket.id), JSON.stringify(data));
}
const active = (t: Ticket) => t.status === "queued" || t.status === "running";
const hasDesign = (t: Ticket) => !!t.sourceTicketId || (t.id >= 100 && t.id <= 130) || Boolean(t.result?.counts || t.result?.awaitingQA);

function originalReview(t: Ticket): Review {
  const login = t.title.includes("登录态");
  return {
    id: 1, created: t.created, hasWord: false,
    document: { summary: t.title + " · 示例需求评审", questions: [{
      id: "Q-001", title: login ? "续期后是否沿用原账号权限？" : "如何核对本次操作结果？",
      source: "变更及验收要点 · " + t.title, description: login ? "登录态续期后需要明确权限边界。" : "需要明确提交成功后的业务验收依据。",
      impact: login ? "会话续期和权限校验用例" : "核心流程与结果回查用例",
      ask: login ? "续期是否改变可访问的功能？" : "应以哪个读回结果作为通过依据？",
      status: "answered", decision: login ? "续期后保留原角色权限，受限操作仍须被拒绝。" : "按本次记录的业务编号重新查询，核对实际保存的值。",
      answer_ref: "示例验收口径",
    }] },
  };
}
function reviewsFor(t: Ticket, data: Dossier): Review[] {
  if (t.inheritedReview) return [t.inheritedReview];
  if (data.reviews.length) return data.reviews;
  if (!hasDesign(t)) return [];
  const initial = originalReview(t);
  if (t.id === 123) Object.assign(initial.document.questions[0], {status: "pending", decision: "", answer_ref: ""});
  return [initial];
}
export function demoReviewBook(t: Ticket): ReviewBook {
  const data = read(t);
  return { reviews: reviewsFor(t, data), replies: data.replies, textReplies: data.textReplies, active: active(t) || data.runs.some(r => r.status === "queued" || r.status === "running") };
}
export function demoRequirementQa(t: Ticket) {
  const data = storedDossier(t);
  const review = reviewsFor(t, data)[0];
  if (!review) return;
  const pendingQuestions = new Set(review.document.questions.filter(q => q.status !== "answered").map(q => q.id));
  const textReplies = new Map(data.textReplies?.filter(reply => !reply.processed).map(reply => [reply.id, reply]));
  const reviewPending = data.replies.some(reply => {
    const textReply = textReplies.get(reply.id);
    return !reply.processed && (!textReply || textReply.submitted || pendingQuestions.has(textReply.questionId));
  });
  const replied = new Set([...textReplies.values()].map(reply => reply.questionId));
  const awaitingReply = [...pendingQuestions].filter(id => !replied.has(id)).length;
  if (awaitingReply || reviewPending) return {awaitingReply, reviewPending};
}
export async function addDemoReply(t: Ticket, file: File) {
  const id = createUuid();
  await storeBlobs([{ id, file }]);
  try {
    const data = read(t);
    data.replies.push({ id, name: file.name, size: file.size, created: Date.now(), processed: false });
    save(t, data);
  } catch (error) {
    await storeBlobs([], [id]);
    throw error;
  }
}
export function addDemoTextReply(t: Ticket, versionId: number, questionId: string, text: string) {
  const data = read(t);
  const review = reviewsFor(t, data)[0];
  if (review?.id !== versionId || !review.document.questions.some(q => q.id === questionId && q.status !== "answered"))
    throw Error("请切换到最新答疑清单后回复");
  if (data.textReplies?.some(reply => reply.questionId === questionId && !reply.processed))
    throw Error("该问题已回复，正在等待评审");
  const id = createUuid();
  const created = Date.now();
  data.replies.push({ id, name: "站内答复-" + questionId + ".md", size: new Blob([text]).size, created, processed: false });
  (data.textReplies ||= []).push({
    id, versionId, questionId, text, author: "示例提测人", created, processed: false, submitted: false, revision: 0,
  });
  save(t, data);
}

export function editDemoTextReply(t: Ticket, id: string, versionId: number, revision: number, text: string) {
  const data = read(t);
  const reply = data.textReplies?.find(item => item.id === id);
  if (!reply || reply.submitted || reply.processed) throw Error("答复已提交评审，不能修改。");
  const review = reviewsFor(t, data)[0];
  if (review?.id !== versionId || !review.document.questions.some(q => q.id === reply.questionId && q.status !== "answered"))
    throw Error("请切换到最新答疑清单后回复");
  if (reply.revision !== revision) throw Error("答复已被更新，请刷新后重新编辑。");
  Object.assign(reply, {versionId, text, revision:revision+1});
  const record = data.replies.find(item => item.id === id);
  if (record) record.size = new Blob([text]).size;
  save(t, data);
}

function pendingReply(data: Dossier) {
  const drafts = new Set(data.textReplies?.filter(reply => !reply.submitted).map(reply => reply.id));
  return data.replies.some(reply => !reply.processed && !drafts.has(reply.id))
    ? "本单有待评审的产品回复，请先到需求答疑继续评审。" : "";
}
function reviewBlock(t: Ticket, data: Dossier) {
  return pendingReply(data) || (reviewsFor(t, data)[0]?.document.questions.some(q => q.status !== "answered")
    ? "需求答疑尚待确认，请先完成评审。" : "");
}
export function demoExecutionBlock(t: Ticket, advance = true) {
  return reviewBlock(t, advance ? read(t) : storedDossier(t));
}

function design(t: Ticket, data: Dossier, now: number) {
  const previous = reviewsFor(t, data);
  const review = originalReview(t);
  const submittedText = (data.textReplies ?? []).filter(r => r.submitted && (r.submittedAt ?? r.created) <= now);
  const submittedIds = new Set(submittedText.map(r => r.id));
  const textIds = new Set(data.textReplies?.map(r => r.id));
  const available = data.replies.filter(r => r.created <= now && (!textIds.has(r.id) || submittedIds.has(r.id)));
  const answer = submittedText.filter(r => r.questionId === "Q-001").at(-1);
  if (answer) Object.assign(review.document.questions[0], {decision: answer.text, answer_ref: answer.author});
  else if (previous[0] && !available.some(r => !r.processed)) {
    review.document.questions = previous[0].document.questions;
  }
  const id = (previous[0]?.id ?? 0) + 1;
  data.reviews = [{ ...review, id, created: now }, ...previous];
  for (const reply of [...available, ...submittedText]) reply.processed = true;
  const block = reviewBlock(t, data);
  if (!block) recordDemoReviewedCases(t);
  return block;
}
export function activeDemoReview(t: Ticket, now = Date.now()) {
  return read(t, now).runs.find(r => r.mode === "design" && (r.status === "queued" || r.status === "running"));
}
export function stopDemoReview(t: Ticket, at = Date.now()) {
  const data = read(t, at);
  const run = data.runs.find(r => r.status === "queued" || r.status === "running");
  if (!run) return false;
  run.status = "blocked";
  run.updated = at;
  run.elapsed = (run.elapsed ?? 0) + run.updated - (run.continuedAt ?? run.created);
  run.note = "用户已停止本次示例评审。";
  save(t, data);
  return true;
}
export function continueDemoReview(t: Ticket) {
  if (demoReviewBook(t).active) throw Error("本单已有任务在处理中。");
  const data = read(t), now = Date.now();
  const questions = reviewsFor(t, data)[0]?.document.questions ?? [];
  for (const reply of data.textReplies ?? []) {
    if (!reply.submitted && !reply.processed && questions.some(q => q.id === reply.questionId && q.status !== "answered")) {
      reply.submitted = true;
      reply.submittedAt = now;
    }
  }
  data.runs.unshift({id: (data.runs[0]?.id ?? 0) + 1, mode: "design", caseIds: [], status: "queued",
    created: now, updated: now, note: "答复已提交评审。", outcomes: []});
  save(t, data);
}

export function demoExecutionOptions(t: Ticket): ExecutionOptions {
  const data = read(t);
  const run = data.runs.reduce<Dossier["runs"][number] | undefined>((last, r) => !last || r.updated > last.updated ? r : last, undefined);
  const latest = run && run.updated >= (t.continuedAt ?? t.retryAt ?? t.created) ? run : undefined;
  const ref = latest ? "b" + latest.id : primaryRef(t);
  const label = latest ? (latest.mode === "design" ? "需求及用例评审" : "选定用例执行") + " · 批次 #" + latest.id : "第 " + ref.slice(1) + " 次提测";
  const status = latest?.status ?? t.status;
  const busy = active(t) || data.runs.some(r => ["queued", "running"].includes(r.status));
  const option: Omit<ExecutionOptions, "canResume" | "reason"> = {
    target: ref + "@" + (latest?.updated ?? t.updated), label, status, active: busy,
  };
  if (!busy && ["failed", "blocked"].includes(t.status) && t.result?.counts && t.resultSuite === "smoke") {
    const smoke = demoCases(t).filter(c => c.smoke && !c.manual);
    const kept = smoke.filter(c => c.outcome?.status === "已通过").length;
    if (kept < smoke.length) option.smokeRetry = {
      target: primaryRef(t) + "@" + t.updated, kept, remaining: smoke.length - kept,
      fullRegression: t.suite === "regression",
    };
    if (option.smokeRetry?.fullRegression && demoAcceptance(t).state === "manual") return {
      ...option, target: option.smokeRetry.target, label: `第 ${primaryRef(t).slice(1)} 次提测`, status: t.status,
      canResume: true, reason: "", manualRegression: true,
      description: "本轮冒烟已人工验收通过。继续执行完整回归，保留原冒烟结论。",
    };
  }
  if (!busy && latest?.mode === "design" && status === "passed" && t.status === "blocked" && !t.result?.counts && !resumeTime(t)) {
    const review = demoReview(t);
    const reason = reviewBlock(t, data) || (!review.cases.length || review.cases.some(r => r.decision !== "approved")
      ? "请先完成本批用例的两轮评审。" : "");
    return {...option, reason, canResume: !reason, reviewBatch: latest.id,
      description: `沿用本批已评审的用例，继续第 ${primaryRef(t).slice(1)} 次提测的业务测试。`,
      preflight: !reason && t.productId && t.projectId && t.agentId ? {projectId:t.projectId, productId:t.productId, agentId:t.agentId,
        environments:(t.environmentIds ?? []).map(id => ({id, name:t.testEnvironments?.find(e => e.id === id)?.name ?? `终端 #${id}`}))} : undefined};
  }
  const reason = busy ? "本单有任务正在排队或执行。" : ["passed", "failed"].includes(status) ? "该批次已有最终结果。" : "";
  return {...option, canResume: !reason, reason};
}

export function retryDemoSmoke(t: Ticket, target: string): Ticket {
  const plan = demoExecutionOptions(t).smokeRetry;
  if (!plan || plan.target !== target) throw Error("冒烟批次已经变化，请重新选择。");
  const note = `示例冒烟补跑 ${plan.remaining} 条并全部通过。` + (plan.fullRegression ? "已继续完成示例完整回归。" : "");
  return finishDemoContinuation(t, note);
}

export function continueDemoRegression(t: Ticket): Ticket {
  return finishDemoContinuation(t, "示例冒烟已人工验收，已模拟完成完整回归。");
}

function finishDemoContinuation(t: Ticket, note: string): Ticket {
  const stamp = Date.now();
  const total = demoCases(t).filter(c => !c.manual && (t.suite === "regression" || c.smoke)).length;
  return {
    ...t, updated: stamp, continuedAt: stamp, status: "passed", resultSuite: t.suite, simulation: false,
    events: [...t.events, { at: stamp, text: note }],
    result: { note, files: ["html", "json"], counts: { total, passed: total, failed: 0, blocked: 0, pending: 0 } },
  };
}

export function resumeDemoBatch(t: Ticket, expected: string) {
  const option = demoExecutionOptions(t);
  if (option.target !== expected || !option.canResume) throw Error(option.reason || "最近批次已经变化，请重新选择。");
  if (option.reviewBatch) {
    startReviewedDemo(t);
    return false;
  }
  const data = read(t), run = data.runs.find(r => expected.startsWith("b" + r.id + "@"));
  if (!run) return false;
  const now = Date.now();
  if (run.mode === "design") {
    run.status = "queued";
    run.continuedAt = now;
    run.note = "已继续本次示例评审。";
  } else {
    const reason = demoExecutionBlock(t);
    if (reason) throw Error(reason);
    const review = demoReview(t);
    if (review.waiting || review.cases.some(r => run.caseIds.includes(r.code) && r.decision !== "approved"))
      throw Error("请先完成两轮用例评审。");
    const cases = demoCases(t);
    run.outcomes = run.caseIds.map(id => run.outcomes.find(o => o.case_id === id && ["已通过","未通过"].includes(o.status))
      ?? {case_id:id, status:"已通过", actual_result:text(cases.find(c=>c.id===id)?.definition["预期结果"])});
    run.status = run.outcomes.some(o => o.status === "未通过") ? "failed" : "passed";
    run.note = "本批剩余用例已按示例数据模拟执行。";
    storeDemoBatch(t,run.id,cases.map(c=>c.definition),run.outcomes);
  }
  run.updated = now;
  save(t, data);
  return true;
}

function demoData(t: Ticket, definition: Case["definition"], run: string, outcome: Outcome): Outcome {
  const plan = definition["测试数据方案"] as DataRequirement[] | undefined;
  if (!plan?.length || !["已通过", "未通过"].includes(outcome.status)) return outcome;
  const environments = t.testEnvironments ?? [];
  const data_bindings = [];
  let capabilities: { key: string; state: string; config: { environmentId: number } }[] = [];
  try {
    if (t.productId) capabilities = JSON.parse(localStorage.getItem("chuanglian.qa.demo.api-data." + t.productId) || "{}").capabilities || [];
  } catch { /* Missing example configuration is treated as unavailable. */ }
  for (const item of plan) {
    const selected = item.terminals?.length ? environments.filter(e => item.terminals!.includes(e.terminal ?? "")) : environments.slice(0, 1);
    if (!selected.length || item.terminals?.some(terminal => !selected.some(e => e.terminal === terminal))) {
      return {case_id: outcome.case_id, status: "阻塞", reason: `测试数据 ${item.key} 缺少所需的示例终端环境`};
    }
    if (item.api_capability && !selected.every(env => capabilities.some(c =>
      c.key === item.api_capability && c.state === "approved" && c.config.environmentId === env.id))) {
      return {case_id: outcome.case_id, status: "阻塞", reason: "示例接口能力未审核或与当前环境不匹配"};
    }
    const key = `DEMO-${t.id}-${run}-${outcome.case_id}-${item.key}`;
    for (const env of selected) data_bindings.push({key: item.key, environment_id: env.id,
      record_id: `${key}-${env.id}`, business_key: key,
      observed: {
        ...Object.fromEntries(item.check_fields.map(field => [field, item.mode === "absent" ? "示例查询为空" : item.condition])),
        ...(item.expected_count ? {"结果总数": item.expected_count} : {}),
        ...(item.expected_count && item.mode === "select_or_create"
          ? {"已核验已有数量": item.expected_count, "本轮新增数量": 0} : {}),
      },
      cleanup_result: item.mode === "create" ? "已模拟清理本轮记录" : undefined});
  }
  return {...outcome, data_bindings};
}

export function demoPreparation(t: Ticket, progress: number): DataPreparationRow[] {
  const automatic = demoCases(t).filter(c => !c.manual);
  const smoke = automatic.filter(c => c.smoke);
  const scope = smoke.length ? smoke : automatic;
  const planned = scope.filter(c => (c.definition["测试数据方案"] as DataRequirement[] | undefined)?.length);
  const completed = Math.floor(progress * planned.length);
  return planned.map((c, index) => {
    const preparing = index >= completed;
    const result = demoData(t, c.definition, primaryRef(t), {case_id: c.id, status: "已通过"});
    return {code: c.id, title: String(c.definition["用例标题"]),
      state: preparing ? "preparing" : result.status === "阻塞" ? "blocked" : "ready",
      reason: preparing ? "" : result.reason ?? ""};
  });
}

export function demoCases(t: Ticket): Case[] {
  if (t.inheritedCases) return t.inheritedCases.map(c=>({...c,
    outcome: !c.manual && t.result?.counts ? demoData(t, c.definition, primaryRef(t), {case_id:c.id,status:"已通过",
      actual_result:text(c.definition["预期结果"]),expected_result:text(c.definition["预期结果"])}) : undefined
  }));
  const failure = demoFailure(t);
  const login = t.title.includes("登录态");
  const load = t.kind === "stress" && t.stress;
  const definitions = load ? ["吞吐量", "P95 响应时间", "错误率"].map(metric => ({
    title: "接口压测 · " + metric,
    steps: `按提测范围对示例接口发起 ${load.concurrency} 并发、共 ${load.requests} 次请求，统计${metric}。`,
    expected: metric + "符合本次性能验收要求",
  })) : t.kind === "api" ? [
    { title: "正常请求", steps: "提交有效请求，按业务编号查询返回记录。", expected: "响应中的业务编号与请求一致。" },
    { title: "必填参数校验", steps: "提交缺少必填字段的请求，再次查询原记录。", expected: "接口拒绝请求，原记录未变更。" },
    { title: "接口业务结果回查", steps: "按本单业务编号再次调用查询接口。", expected: "查询结果与预期值一致。" },
  ] : [
    { title: login ? "有效会话续期后继续访问" : "核心业务流程", steps: login ? "以示例普通用户登录，续期后再次进入个人中心。" : "进入本单测试端，用本轮准备的唯一名称提交记录。", expected: login ? "个人中心仍可访问，显示当前账号。" : "重新进入详情能够查到本次提交的记录。" },
    { title: login ? "普通角色访问受限功能" : "边界输入校验", steps: login ? "使用续期后的普通用户会话访问管理员功能。" : "将必填输入留空后提交，再按编号查询。", expected: login ? "访问被拒绝，角色权限保持不变。" : "页面提示补全必填项，没有新增无效记录。" },
    { title: failure.title, steps: failure.steps, expected: failure.expected },
  ];
  const cases: Case[] = definitions.map(({title, steps, expected}, i) => {
    const id = "DEMO-00" + (i + 1);
    const stagedSmoke = t.designScope === "full" && t.suite === "smoke";
    const smoke = (t.suite === "smoke" && !stagedSmoke) || i !== 1;
    const status = i < 2 ? "已通过" : t.status === "failed" ? "未通过" : t.status === "blocked" ? "阻塞" : "已通过";
    const outcome: Outcome | undefined = t.result?.counts && (!stagedSmoke || smoke) ? {
      case_id: id, status, expected_result: expected,
      actual_result: status === "阻塞" ? t.result.note : status === "未通过" ? failure.actual : expected,
      ...(status === "未通过" ? { evidence: failure.evidence } : {}),
    } : undefined;
    const definition = {
      ...(load || t.kind === "api" ? {case_type: "api"} : {}),
      用例编号: id, 用例标题: title, 测试模块: t.title, 优先级: smoke ? "高" : "中",
      前置条件: "进入" + t.project + "的示例测试端。", 操作步骤: steps, 预期结果: expected,
      需求依据: t.scope, 备注: smoke ? "【冒烟】示例用例" : "示例用例",
      测试数据方案: !login && !load && t.kind !== "api" && i === 0 ? [{key: "record", mode: "absent", condition: "本轮唯一名称尚无同名记录",
        prepare: "按本轮批次生成唯一名称，在示例列表查询", locate: "按完整名称精确匹配", check_fields: ["匹配记录数"], cleanup: "按本轮新增记录的 ID 模拟清理"}] : [],
    };
    return { id, smoke, manual: false, outcome: outcome && demoData(t, definition, primaryRef(t), outcome), definition };
  });
  const byId=new Map(cases.map(c=>[c.id,c]));
  const seen=new Set(cases.map(c=>token(c.definition)));
  const rows: Record<string,Record<string,unknown>>={};
  for(const input of t.suiteInputs??[]){
    const key=token(input.definition);
    if(!seen.has(key)){const id="LIB-"+input.revision; rows[id]={...input.definition,用例编号:id}; seen.add(key);}
  }
  Object.assign(rows,editedDefinitions(t.id));
  const archive=frozenDemo(t);
  const frozen=new Map(archive?.cases.map(row=>[row.code,row]));
  for(const [id,def] of Object.entries(rows)){
    const prior=frozen.get(id);
    byId.set(id,{id,definition:def,smoke:String(def["备注"]??"").includes("【冒烟】"),
      manual:/手动执行|【暂缓执行】|学员端暂缓执行/.test(String(def["备注"]??"")),outcome:archive ? (prior?.signature===token(def)?prior.outcome:undefined) : t.result?.counts?{case_id:id,status:"已通过",actual_result:text(def["预期结果"])}:undefined});
  }
  const staged = t.designScope === "full" && t.suite === "smoke";
  const selected = new Set((t.suiteInputs ?? []).map(input => "LIB-" + input.revision));
  return [...byId.values()].filter(c => !staged || t.designSupplementStatus === "passed" || c.smoke || selected.has(c.id));
}
export function demoCaseBook(t: Ticket): CaseBook {
  const data = read(t);
  const cases = hasDesign(t) || data.reviews.length ? demoCases(t) : [];
  const preparations = new Map(t.demoDataPreparation?.map(row => [row.code, row]));
  for (const c of cases) {
    const latest = data.runs.find(r => r.updated >= t.updated && r.caseIds.includes(c.id));
    if (latest) c.outcome = latest.outcomes.find(o => o.case_id === c.id);
    else if (preparations.has(c.id)) c.preparation = preparations.get(c.id);
    if (data.manualOutcomes?.[c.id]) c.outcome = data.manualOutcomes[c.id];
    const ref = latest ? `b${latest.id}` : primaryRef(t);
    const updated = latest?.updated ?? t.updated;
    const basis = JSON.stringify([ref, updated, c.definition, c.outcome]);
    const decision = data.manualDecisions?.[c.id];
    c.manualVersion = JSON.stringify([basis, decision?.at, decision?.action]);
    c.manualPass = demoManualPass(t, c, ref, updated);
    if (decision?.basis === basis && decision.action === "pass") {
      c.manualPass = [...(c.manualPass ?? []), { actor: "示例 QA", at: decision.at, remark: decision.remark }];
    }
  }
  const failure = demoFailure(t);
  const defects = t.result?.counts?.failed ? [{ batch: 0, record: {
    缺陷编号: "BUG-DEMO-" + t.id, 标题: failure.title, 状态: "待修复", 严重程度: "一般",
    用例编号: failure.case_id, 测试模块: t.title, "环境/版本": [t.target, t.version].join(" · "),
    复现步骤: failure.steps, 实际结果: failure.actual, 预期结果: failure.expected, 证据: failure.evidence,
  }}] : [];
  return { cases, functionTree: demoReview(t).functionTree, runs: data.runs, defects, attempts: [], assets: [],
    activity: { executionBlock: reviewBlock(t, data), revision: "", runs: [], primary: [] },
  };
}
export function changeDemoManualPass(t: Ticket, targets: ManualCaseTarget[], action: "pass" | "revoke", remark: string) {
  const selected = new Set(targets.map(c => c.code));
  if (!selected.size || selected.size !== targets.length)
    throw new Error("请选择用例，同一条用例不能重复提交。");
  const book = demoCaseBook(t);
  const cases = new Map(book.cases.map(c => [c.id, c]));
  if (active(t) || book.runs.some(r => (r.status === "queued" || r.status === "running") &&
    (r.mode === "design" || r.caseIds.some(id => selected.has(id)))))
    throw new Error("所选用例有任务正在排队或执行，请等任务结束后再操作。");
  const at = Date.now();
  const entries = targets.map(({ code, version }) => {
    const c = cases.get(code);
    if (!c || c.manualVersion !== version) throw new Error(`用例 ${code} 的结果已变化，请刷新后再操作。`);
    if (action === "revoke" ? !c.manualPass?.some(mark => !mark.issue) : !canManuallyPass(c))
      throw new Error(`用例 ${code} 当前无需更新人工通过状态。`);
    const [basis] = JSON.parse(version) as [string];
    return [code, { basis, action, at, remark }] as const;
  });
  const data = storedDossier(t);
  data.manualDecisions = { ...data.manualDecisions, ...Object.fromEntries(entries) };
  save(t, data);
}
export function recordDemoManualOutcome(t: Ticket, code: string, outcome: Outcome) {
  const data = read(t);
  data.manualOutcomes = { ...data.manualOutcomes, [code]: outcome };
  save(t, data);
}
export function recordDemoBatch(t: Ticket, mode: Run["mode"], ids: string[], options: { partial?: boolean } = {}) {
  if (demoReviewBook(t).active) throw new Error("本单正在执行，请等待当前任务完成。");
  const data = read(t), now = Date.now();
  const runId = (data.runs[0]?.id ?? 0) + 1;
  let outcomes: Outcome[] = [];
  let designBlock = "";
  if (mode === "design") designBlock = design(t, data, now);
  else {
    const block = demoExecutionBlock(t);
    if (block) throw new Error(block);
    const reviews = demoReview(t);
    if((reviews.waiting && !options.partial) || reviews.cases.some(r=>ids.includes(r.code)&&r.decision!=="approved")) throw Error("请先完成两轮用例评审");
    const cases = demoCaseBook(t).cases;
    outcomes = [...new Set(ids)].map(id => {
      const c = cases.find(c => c.id === id);
      if (!c) throw new Error("此用例不属于本提测单。");
      return demoData(t, c.definition, `b${runId}`, c.outcome || { case_id: id, status: "已通过", actual_result: String(c.definition["预期结果"]) });
    });
    if (!outcomes.length) throw new Error("请选择用例。");
  }
  const status = designBlock || outcomes.some(o => o.status === "阻塞") ? "blocked" :
    outcomes.some(o => o.status === "未通过") ? "failed" : "passed";
  data.runs.unshift({ id: runId, mode, caseIds: outcomes.map(o => o.case_id),
    created: now, updated: now, status, note: mode === "design" ? designBlock || "需求答疑及两轮用例评审已完成。" : "已按示例数据模拟执行。", outcomes });
  if(mode==="execute") storeDemoBatch(t,data.runs[0].id,demoCases(t).map(c=>c.definition),outcomes);
  save(t, data);
}
function download(name: string, content: BlobPart, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function exportDemoRecords(t: Ticket, book: CaseBook, kind: "cases" | "defects") {
  const payload = kind === "cases" ? { cases: book.cases.map(c => ({ ...c.definition, 用例状态: caseResult(c),
    ...(c.manualPass?.length ? {备注: [c.definition["备注"], manualPassNote(c)].filter(Boolean).join("\n")} : {}) })) }
    : { bugs: book.defects.map(d => ({ ...d.record, 平台批次: d.batch })) };
  download(formatId(t.id) + "-示例-" + kind + ".json", JSON.stringify({ demo: true, project_id: "qa-" + t.id, ...payload }, null, 2), "application/json");
}
export async function downloadDemoReview(t: Ticket, review: Review, bundle = false) {
  const lines = [t.title, "示例需求答疑 · 版本 " + review.id, review.document.summary, ...review.document.questions.flatMap(q =>
    [q.id + " " + q.title, q.source, q.description, q.impact, q.ask, q.decision, q.answer_ref])];
  const name = formatId(t.id) + "-示例答疑-v" + review.id, md = lines.join("\n\n");
  if (bundle) {
    const { strToU8, zipSync } = await import("fflate");
    download(name + ".zip", new Uint8Array(zipSync({ [name + ".md"]: strToU8(md) })), "application/zip");
  } else download(name + ".md", md, "text/markdown;charset=utf-8");
}

// Use inline strings so a ticket title beginning with "=" stays text in Excel.
export async function downloadDemoDefectsExcel(t: Ticket, book: CaseBook) {
  const { strToU8, zipSync } = await import("fflate");
  const records = book.defects.map(d => ({ ...d.record, 平台批次: d.batch } as Record<string, unknown>));
  const columns = Object.keys(records[0] ?? {
    缺陷编号: "", 严重程度判定依据: "", 标题: "", 严重程度: "", 状态: "", 关闭原因: "",
    处理人: "", 修复说明: "", 修复版本: "", 用例编号: "", 发现版本: "", 测试环境: "",
    前置条件: "", 复现步骤: "", 预期结果: "", 实际结果: "", "测试数据/记录": "", 证据: "", 外部缺陷单: "",
  });
  const rows = [columns, ...records.map(row => columns.map(key => String(row[key] ?? "")))];
  const xmlText = (text: string) => text.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const sheet = rows.map(row => "<row>" + row.map(value => '<c t="inlineStr"><is><t xml:space="preserve">' + xmlText(value) + "</t></is></c>").join("") + "</row>").join("");
  const main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
  const rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
  const relationships = (type: string, target: string) => '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="' + rel + '/' + type + '" Target="' + target + '"/></Relationships>';
  const files = {
    "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
    "_rels/.rels": relationships("officeDocument", "xl/workbook.xml"),
    "xl/workbook.xml": '<workbook xmlns="' + main + '" xmlns:r="' + rel + '"><sheets><sheet name="缺陷报告" sheetId="1" r:id="r1"/></sheets></workbook>',
    "xl/_rels/workbook.xml.rels": relationships("worksheet", "worksheets/sheet1.xml"),
    "xl/worksheets/sheet1.xml": '<worksheet xmlns="' + main + '"><sheetData>' + sheet + "</sheetData></worksheet>",
  };
  const archive = zipSync(Object.fromEntries(Object.entries(files).map(([name, xml]) => [name, strToU8(xml)])));
  download(formatId(t.id) + "-示例缺陷.xlsx", new Uint8Array(archive), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
}
