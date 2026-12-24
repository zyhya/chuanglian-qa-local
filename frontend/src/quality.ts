import { ref } from "vue";
import type { Catalog, Entry } from "./catalog";
import type { Acceptance, Ticket, Space } from "./tickets";
import type { Case, Outcome } from "./casework";
import { api } from "./api";
import { demoCaseBook, demoCases, demoExecutionBlock, recordDemoManualOutcome } from "./demoDossier";
import { isSmoke, smokeRemark } from "./caseMeta";
import type { ConfirmedIssue, IntakeDraft } from "./issueIntake";

export type Definition = Record<string, any>;
export type Revision = {
  id: number;
  item: number;
  version: number;
  definition: Definition;
  terminals: string[];
  tags: string[];
  source: { ticket: number | null; ref: string; code: string; file?: string };
  approved?: boolean;
  scriptBound?: boolean;
};
export type Suite = {
  id: number;
  name: string;
  version: number;
  members: number[];
  memberKeys?: number[];
};
export type Library = {
  cases: Revision[];
  suites: Suite[];
  heads?: Record<number, { revision: number; release?: string }>;
  releases?: Record<
    string,
    { published: number; signatures: Record<number, string> }
  >;
};
export type Target = {
  productId: number;
  version: string;
  environmentIds: number[];
  testEnvironments?: Entry[];
  target?: string;
  product?: string;
};
export type ReportRow = {
  sources?: Source[];
  code: string;
  definition: Definition | null;
  signature: string;
  outcome: Outcome;
};
export type Report = { ref: string; target: Target; cases: ReportRow[] };
export type IssueEvent = {
  at: number;
  actor: string;
  action: string;
  detail: string;
  previous: string;
  state: string;
};
export type Issue = {
  id: number;
  number: string;
  handler: string;
  resolution: string;
  fixVersion: string;
  revision: number;
  originRef?: string;
  events: IssueEvent[];
  productId: number;
  state: string;
  parent?: number;
  external: string;
  record: Definition;
  sources: { ref: string; code: string; manual?: boolean; manualCase?: boolean }[];
  manual?: boolean;
  manualCase?: boolean;
  manualVerify?: boolean;
  ai?: boolean;
};
export type Source = {
  kind: string;
  code?: string;
  ref?: string;
  name?: string;
  revision?: number;
  version?: number;
};
export type Retest = {
  id: number;
  issue: number;
  scope: string;
  created: number;
  original: string;
  regression: string;
  overall: string;
  groups: {
    run: number;
    number?: number;
    target: Target;
    items: {
      code: string;
      title: string;
      signature: string;
      sources: Source[];
      status: string;
    }[];
    status: string;
  }[];
};
export type IssueBook = {
  defectAssets?: { batch: number; number?: number; kind: string; ref: string }[];
  issues: Issue[];
  retests: Retest[];
  reports: { ref: string; label: string }[];
};
export type ReviewRow = {
  code: string;
  definition: Definition;
  token: string;
  decision: string;
  reviewSource?: string;
};
export type FunctionPath = { key: string; label: string; value: string };
export type FunctionNode = {
  featureId: string;
  parentId?: string | null;
  featurePoint: string;
  sourceType: string;
  sourceRef: string;
  riskLevel: string;
  paths: FunctionPath[];
  declaredStatus: string;
  state: "covered" | "pending" | "uncovered" | "excluded";
  uncoveredReason: string;
  caseIds: string[];
  approvedCaseIds: string[];
  pendingCaseIds: string[];
  linkedCases: { code: string; title: string; priority: string; decision: string }[];
};
export type FunctionTree = {
  nodes: FunctionNode[];
  summary: { total: number; covered: number; pending: number; uncovered: number; excluded: number };
};
export type ReReviewScope = {
  mode: "incremental" | "initial-full" | "unavailable";
  available: boolean;
  reason: string;
  baselineVersion: number | null;
  added: number;
  modified: number;
  unchanged: number;
  caseIds: string[];
  features: { featureId: string; featurePoint: string }[];
  units: { id: string; title: string }[];
  summary: string;
  frozen?: boolean;
};
export type ReviewBook = {
  cases: ReviewRow[];
  coverageSummary?: {
    units: number;
    rules: number;
    methods: number;
    conditions: number;
    coveredConditions: number;
    missingConditions: { ruleId: string; method: string; itemId: string; condition: string; expected: string }[];
  };
  coverage: {
    id: string;
    title: string;
    rules: string[];
    points?: {
      rule: string;
      caseIds: string[];
      analysisRuleIds?: string[];
      methods?: {
        ruleId: string;
        method: string;
        itemId: string;
        condition: string;
        expected: string;
        caseIds: string[];
      }[];
      dimensions?: { axis: string; value: string; caseIds: string[] }[];
    }[];
    caseIds: string[];
    excluded?: boolean;
    gap?: boolean;
  }[];
  functionTree?: FunctionTree;
  reReviewScope?: ReReviewScope;
  waiting: boolean;
  active: boolean;
};
export type TargetInput = Target & {
  suiteIds: number[];
  revisionIds: number[];
};
export type Choice = {
  definition: Definition;
  revision: number;
  approved?: boolean;
  sources: Source[];
};
const catalogKey = "chuanglian.qa.demo.quality.library.v1";
const ticketKey = (id: number) => "chuanglian.qa.demo.quality.ticket." + id;
type DemoTicket = {
  drafts: Record<string, Definition>;
  approvals: Record<string, { token: string; decision: string; source?: string }>;
  resumeAt: number;
  awaitingStart?: number;
  attempt: number;
  issues: Issue[];
  retests: Retest[];
  requests: Record<string, { signature: string; id: number }>;
  pendingRetest?: { batch: Retest; reports: Report[]; end: number };
  reports: Record<string, Report>;
  caseFeatures?: Record<string, string[]>;
  incrementalBaseline?: Record<string, Definition>;
};
export const changed = ref(0);
if (typeof window !== "undefined")
  window.addEventListener("storage", (e) => {
    if (e.key === null || e.key.startsWith("chuanglian.qa.demo.quality."))
      changed.value++;
  });
function read<T>(key: string, fallback: T): T {
  const value = localStorage.getItem(key);
  return value ? JSON.parse(value) : fallback;
}
function detail(id: number): DemoTicket {
  return read(ticketKey(id), {
    drafts: {},
    approvals: {},
    resumeAt: 0,
    attempt: 0,
    issues: [],
    retests: [],
    requests: {},
    reports: {},
    caseFeatures: {},
  });
}
function write(id: number, v: DemoTicket) {
  localStorage.setItem(ticketKey(id), JSON.stringify(v));
  changed.value++;
}
function books(): Record<number, Library> {
  return read(catalogKey, {});
}
export function saveBook(pid: number, book: Library) {
  localStorage.setItem(catalogKey, JSON.stringify({ ...books(), [pid]: book }));
  changed.value++;
}
export function text(v: unknown): string {
  return Array.isArray(v)
    ? v.map(text).join("\n")
    : v == null
      ? ""
      : typeof v === "object"
        ? JSON.stringify(v)
        : String(v);
}
export function token(d: Definition) {
  return JSON.stringify(
    Object.keys(d)
      .sort()
      .filter(
        (k) =>
          ![
            "用例编号",
            "用例状态",
            "截图证据",
            "实际结果",
            "执行证据",
          ].includes(k),
      )
      .map((k) => [k, d[k]]),
  );
}
const next = (ids: number[]) => Math.max(0, ...ids) + 1;
export function seedLibrary(c: Catalog, pid: number): Library {
  const old = books()[pid];
  if (old) return old;
  const product = c.products.find((x) => x.id === pid),
    envs = c.environments.filter((e) => e.productId === pid);
  const titles =
    product?.name === "商品服务示例产品"
      ? ["单个商品上架", "批量上架部分失败时的数据一致性"]
      : product?.id === c.demoInventoryId
        ? ["库存展示"]
        : [];
  const cases = titles.map((title, i) => ({
    id: pid * 1000 + i + 1,
    item: pid * 1000 + i + 1,
    version: 1,
    source: { ticket: 128, ref: "示例基线", code: "REG-00" + (i + 1) },
    tags: ["库存更新", "商品上架"],
    terminals: envs.map((e) => e.terminal || "web"),
    definition: {
      用例编号: "REG-00" + (i + 1),
      用例标题: title,
      测试模块: title === "库存展示" ? "库存" : "商品上架",
      前置条件: "登录对应产品的示例测试端",
      操作步骤: "创建商品 DEMO-SKU，执行" + title + "，按商品编号分别回查。",
      预期结果:
        title === "库存展示"
          ? "库存展示等于实际可售库存。"
          : "逐项查询结果与实际操作一致。",
      需求依据: "商品与库存更新后逐项回查",
      备注: "【冒烟】核心回归",
    },
  }));
  return {
    cases,
    suites: cases.length
      ? [
          {
            id: pid * 1000 + 1,
            name:
              product?.id === c.demoInventoryId
                ? "库存展示回归"
                : "商品上架核心回归",
            version: 1,
            members: cases.map((r) => r.id),
          },
        ]
      : [],
  };
}
export async function library(
  space: Space,
  c: Catalog,
  pid: number,
): Promise<Library> {
  return space === "demo"
    ? seedLibrary(c, pid)
    : api("products/" + pid + "/library");
}
export async function saveSuite(
  space: Space,
  c: Catalog,
  pid: number,
  input: { id?: number; version?: number; name: string; members: number[] },
) {
  if (space === "team") {
    await api("products/" + pid + "/suites", "POST", input);
    changed.value++;
    return;
  }
  const b = seedLibrary(c, pid),
    prior = b.suites.find((s) => s.id === input.id);
  if (
    !input.name.trim() ||
    b.suites.some((x) => x.id !== input.id && x.name === input.name)
  )
    throw Error("请填写不重复的套件名称");
  if (prior && prior.version !== input.version)
    throw Error("套件已更新，请刷新");
  const valid = b.cases.filter((r) => input.members.includes(r.id));
  if (
    valid.length !== input.members.length ||
    new Set(valid.map((r) => r.item)).size !== valid.length
  )
    throw Error("同一用例请选择一个版本");
  const row = {
    ...input,
    members: input.members.map(
      (id) => b.heads?.[b.cases.find((r) => r.id === id)!.item]?.revision ?? id,
    ),
    id: prior?.id ?? next(b.suites.map((r) => r.id)),
    version: (prior?.version ?? 0) + 1,
  };
  saveBook(pid, {
    ...b,
    suites: [row, ...b.suites.filter((s) => s.id !== row.id)],
  });
}
export function choices(
  book: Library,
  suites: number[],
  revisions: number[] = [],
): Choice[] {
  const picked = new Map<string, Choice>();
  function add(id: number, s: Source) {
    const r = book.cases.find((r) => r.id === id);
    if (!r) throw Error("找不到所选用例版本");
    const key = token(r.definition);
    const row = picked.get(key) ?? {
      definition: r.definition,
      revision: r.id,
      approved: r.approved !== false,
      sources: [],
    };
    row.sources.push({ ...s, revision: r.id });
    picked.set(key, row);
  }
  for (const id of revisions) add(id, { kind: "case" });
  for (const id of suites) {
    const s = book.suites.find((r) => r.id === id);
    if (!s) throw Error("套件不存在");
    if (!s.members.length) throw Error("所选回归套件为空，请先添加用例");
    for (const i of s.members)
      add(i, { kind: "suite", name: s.name, version: s.version });
  }
  return [...picked.values()];
}
export function frozenDemo(t: Ticket) {
  return detail(t.id).reports[primaryRef(t)];
}
export function editedDefinitions(id: number) {
  return detail(id).drafts;
}
export function checkDemoCaseTypes(kind: Ticket["kind"], choices: Choice[]) {
  for (const {definition: d} of choices) {
    const api = d.case_type === "api" || Boolean(d["请求数据"] || d["响应数据"]);
    if ((kind === "ui" && api) || ((kind === "api" || kind === "stress") && d.case_type === "ui"))
      throw Error("所选用例与本单测试类型不一致，请分开提测");
  }
}
export function demoDefinitions(t: Ticket) {
  return demoCases(t).map((c) => c.definition);
}
export function recordDemoReviewedCases(t: Ticket) {
  const saved = detail(t.id);
  for (const definition of demoDefinitions(t)) {
    saved.approvals[String(definition["用例编号"])] = {
      token: token(definition),
      decision: "approved",
    };
  }
  write(t.id, saved);
}
export function storeDemoBatch(
  t: Ticket,
  id: number,
  definitions: Definition[],
  outcomes: Outcome[],
) {
  const d = detail(t.id),
    ref = "b" + id;
  if (d.reports[ref]) return;
  d.reports[ref] = {
    ref,
    target: targetOf(t),
    cases: outcomes.map((o) => {
      const def =
        definitions.find((row) => row["用例编号"] === o.case_id) ?? null;
      return {
        code: o.case_id,
        definition: def,
        signature: def ? token(def) : "",
        outcome: o,
      };
    }),
  };
  write(t.id, d);
}
function demoFeatureId(name: string) {
  let hash = 2166136261;
  for (const char of name) {
    hash ^= char.codePointAt(0) ?? 0;
    hash = Math.imul(hash, 16777619);
  }
  return "DEMO-F" + (hash >>> 0).toString(36).toUpperCase().padStart(6, "0").slice(-6);
}
function demoFunctionTree(t: Ticket, rows: ReviewRow[]): FunctionTree {
  const data = detail(t.id);
  const modules = [...new Set(rows.map((row) => String(row.definition["测试模块"] || "通用功能").trim() || "通用功能"))].sort();
  const ids = new Map(modules.map((name) => [name, demoFeatureId(name)]));
  for (const featureIds of Object.values(data.caseFeatures ?? {})) {
    for (const featureId of featureIds) {
      if (![...ids.values()].includes(featureId)) ids.set(featureId, featureId);
    }
  }
  const nodes: FunctionNode[] = [...ids.entries()].map(([name, featureId]) => {
    const linked = rows.filter((row) =>
      (data.caseFeatures?.[row.code]?.includes(featureId)) || ids.get(String(row.definition["测试模块"] || "通用功能").trim() || "通用功能") === featureId
    ).map((row) => ({
      code: row.code,
      title: row.definition["用例标题"],
      priority: String(row.definition["优先级"] || ""),
      decision: row.decision,
    }));
    const pending = linked.filter((row) => row.decision !== "approved");
    const approved = linked.filter((row) => row.decision === "approved");
    return {
      featureId,
      parentId: null,
      featurePoint: featureId.startsWith("DEMO-F") ? name : featureId,
      sourceType: "user_confirmed",
      sourceRef: t.scope || "示例提测范围",
      riskLevel: "",
      paths: [{ key: "normal_path", label: "正常", value: "按示例提测范围完成核心业务并回查结果" }],
      declaredStatus: linked.length ? "covered" : "uncovered",
      state: pending.length ? "pending" : linked.length ? "covered" : "uncovered",
      uncoveredReason: linked.length ? "" : "尚未关联用例",
      caseIds: linked.map((row) => row.code),
      approvedCaseIds: approved.map((row) => row.code),
      pendingCaseIds: pending.map((row) => row.code),
      linkedCases: linked,
    };
  });
  return {
    nodes,
    summary: {
      total: nodes.length,
      covered: nodes.filter((node) => node.state === "covered").length,
      pending: nodes.filter((node) => node.state === "pending").length,
      uncovered: nodes.filter((node) => node.state === "uncovered").length,
      excluded: nodes.filter((node) => node.state === "excluded").length,
    },
  };
}
export function demoReview(t: Ticket): ReviewBook {
  const d = detail(t.id);
  const rows = demoDefinitions(t).map((def) => {
    const code = String(def["用例编号"]),
      hash = token(def);
    const known = d.approvals[code];
    const decision =
      known?.token === hash
        ? known.decision
        : (t.sourceTicketId || t.id <= 130 ||
              t.result?.counts ||
              t.suiteInputs?.some(
                (i) => i.approved !== false && token(i.definition) === hash,
              )) &&
            !d.drafts[code]
          ? "approved"
          : "pending";
    return { code, definition: def, token: hash, decision, reviewSource: decision === "approved" ? known?.source ?? "" : "" };
  });
  const tree = demoFunctionTree(t, rows);
  const pending = rows.filter((row) => row.decision !== "approved");
  const baseline = d.incrementalBaseline;
  let reReviewScope: ReReviewScope;
  if (!baseline) {
    reReviewScope = pending.length
      ? {
          mode: "initial-full", available: true, reason: "", baselineVersion: null,
          added: 0, modified: pending.length, unchanged: rows.length - pending.length,
          caseIds: pending.map((row) => row.code),
          features: tree.nodes.filter((node) => node.pendingCaseIds.length).map((node) => ({ featureId: node.featureId, featurePoint: node.featurePoint })),
          units: pending.length ? [{ id: "scope", title: t.scope }] : [],
          summary: `尚未建立已通过基线，本次将完成首次完整评审，共 ${pending.length} 条待评审用例。`,
        }
      : { mode: "unavailable", available: false, reason: "暂无待评审的修改或新增用例。", baselineVersion: null, added: 0, modified: 0, unchanged: rows.length, caseIds: [], features: [], units: [], summary: "暂无待评审的修改或新增用例。" };
  } else {
    const pendingCodes = new Set(pending.map((row) => row.code));
    const added = rows.filter((row) => pendingCodes.has(row.code) && !(row.code in baseline));
    const modified = rows.filter((row) => pendingCodes.has(row.code) && row.code in baseline && token(row.definition) !== token(baseline[row.code]));
    const features = tree.nodes.filter((node) => node.pendingCaseIds.length).map((node) => ({ featureId: node.featureId, featurePoint: node.featurePoint }));
    const units = features.length ? [{ id: "scope", title: t.scope }] : [];
    const unknown = pending.filter((row) => !added.includes(row) && !modified.includes(row));
    if (!pending.length) {
      reReviewScope = { mode: "unavailable", available: false, reason: "暂无待评审的修改或新增用例。", baselineVersion: 1, added: 0, modified: 0, unchanged: rows.length, caseIds: [], features: [], units: [], summary: "暂无待评审的修改或新增用例。" };
    } else if (unknown.length) {
      reReviewScope = { mode: "unavailable", available: false, reason: "待评审内容包含需求口径变化或基线不一致，需执行完整评审，本次未启动执行器。", baselineVersion: 1, added: added.length, modified: modified.length, unchanged: rows.length - pending.length, caseIds: pending.map((row) => row.code), features, units, summary: "本次修改超出已通过用例基线，需执行完整评审。" };
    } else if (!features.length && !units.length) {
      reReviewScope = { mode: "unavailable", available: false, reason: "修改或新增用例尚未关联有效功能点或需求章节，请先补充功能关联后再提交。", baselineVersion: 1, added: added.length, modified: modified.length, unchanged: rows.length - pending.length, caseIds: pending.map((row) => row.code), features, units, summary: "修改或新增用例尚未关联有效功能点或需求章节。" };
    } else {
      reReviewScope = {
        mode: "incremental", available: true, reason: "", baselineVersion: 1,
        added: added.length, modified: modified.length, unchanged: rows.length - pending.length,
        caseIds: pending.map((row) => row.code), features, units,
        summary: `本次仅复核 ${modified.length} 条修改、${added.length} 条新增，涉及 ${features.length} 个功能点、${units.length} 个需求章节，其余 ${rows.length - pending.length} 条沿用已评审结论。`,
      };
    }
  }
  const coveredCodes = rows
    .filter((r) => r.definition["需求依据"])
    .map((r) => r.code);
  return {
    cases: rows,
    coverageSummary: {
      units: 1,
      rules: 1,
      methods: 1,
      conditions: 1,
      coveredConditions: coveredCodes.length ? 1 : 0,
      missingConditions: coveredCodes.length ? [] : [{
        ruleId: "DEMO-R1", method: "scenario", itemId: "DEMO-R1-S1",
        condition: "按示例提测范围完成页面操作或业务提交",
        expected: "结果可观察并能在对应入口重新查询",
      }],
    },
    coverage: [
      {
        id: "scope",
        title: t.scope,
        rules: [t.scope || "示例功能规则"],
        points: [{
          rule: t.scope || "示例功能规则",
          caseIds: coveredCodes,
          analysisRuleIds: ["DEMO-R1"],
          methods: [{
            ruleId: "DEMO-R1", method: "scenario", itemId: "DEMO-R1-S1",
            condition: "按示例提测范围完成页面操作或业务提交",
            expected: "结果可观察并能在对应入口重新查询",
            caseIds: coveredCodes,
          }],
          dimensions: [],
        }],
        caseIds: coveredCodes,
      },
    ],
    functionTree: tree,
    reReviewScope,
    waiting: Boolean(t.result?.awaitingQA),
    active: ["running", "queued"].includes(t.status),
  };
}
export function resumeTime(t: Ticket) {
  void changed.value;
  const state = detail(t.id);
  return state.attempt === (t.retryAt ?? t.created) ? state.resumeAt : 0;
}
export function demoAwaitingStart(t: Ticket) {
  void changed.value;
  const state = detail(t.id);
  return state.attempt === (t.retryAt ?? t.created) ? state.awaitingStart ?? 0 : 0;
}
export function waitForDemoStart(t: Ticket, reviewedAt = Date.now()) {
  const d = detail(t.id);
  d.attempt = t.retryAt ?? t.created;
  d.resumeAt = 0;
  d.awaitingStart = reviewedAt;
  write(t.id, d);
}
export function startReviewedDemo(t: Ticket, reviewedAt = Date.now()) {
  const d = detail(t.id);
  d.attempt = t.retryAt ?? t.created;
  d.resumeAt = reviewedAt;
  d.awaitingStart = 0;
  write(t.id, d);
}
export async function loadReview(space: Space, t: Ticket): Promise<ReviewBook> {
  return space === "demo" ? demoReview(t) : api("tickets/" + t.id + "/review");
}
export async function decide(
  space: Space,
  t: Ticket,
  action: string,
  rows: { code: string; token: string; definition?: Definition; featureId?: string }[],
  resume = false,
) {
  if (space === "team") {
    const result = await api("tickets/" + t.id + "/review", "POST", { action, rows, resume });
    changed.value++;
    return result as { mode?: string; scope?: string };
  }
  if (action === "edit") await archiveDemo(t);
  const current = demoReview(t),
    d = detail(t.id);
  if (current.active) throw Error("请等待当前任务结束");
  if (action === "revise") {
    if (!current.waiting && t.status !== "blocked") throw Error("本单没有等待复核的设计");
    const incremental = Boolean(d.incrementalBaseline);
    const pending = current.cases.filter((row) => row.decision !== "approved");
    for (const row of pending) d.approvals[row.code] = { token: row.token, decision: "approved" };
    d.incrementalBaseline = Object.fromEntries(current.cases.map((row) => [row.code, JSON.parse(JSON.stringify(row.definition))]));
    d.resumeAt = 0;
    d.awaitingStart = Date.now();
    d.attempt = t.retryAt ?? t.created;
    write(t.id, d);
    return { mode: incremental ? "incremental" : "full" };
  }
  if (action === "approve" && demoExecutionBlock(t))
    throw Error(demoExecutionBlock(t));
  for (const r of rows) {
    const old = current.cases.find((x) => x.code === r.code);
    if ((old?.token ?? "") !== r.token) throw Error("用例已更新，请刷新");
    if (action === "edit" && !d.incrementalBaseline && current.cases.some((row) => row.decision === "approved")) {
      d.incrementalBaseline = Object.fromEntries(
        current.cases.filter((row) => row.decision === "approved").map((row) => [row.code, JSON.parse(JSON.stringify(row.definition))]),
      );
    }
    if (action === "edit" && r.definition) d.drafts[r.code] = r.definition;
    if (action === "edit" && r.featureId) {
      d.caseFeatures ??= {};
      d.caseFeatures[r.code] = [...new Set([...(d.caseFeatures[r.code] ?? []), r.featureId])];
    }
    d.approvals[r.code] = {
      token: r.definition ? token(r.definition) : r.token,
      decision:
        action === "approve"
          ? "approved"
          : action === "return"
            ? "returned"
            : "pending",
    };
  }
  if (resume) {
    if (demoExecutionBlock(t)) throw Error(demoExecutionBlock(t));
    if (
      !current.waiting ||
      current.cases.some(
        (r) => (d.approvals[r.code]?.decision ?? r.decision) !== "approved",
      )
    )
      throw Error("请先完成本批用例的两轮评审");
    d.resumeAt = Date.now();
    d.attempt = t.retryAt ?? t.created;
  }
  write(t.id, d);
  return {};
}

export async function setCaseSmoke(
  space: Space,
  t: Ticket,
  code: string,
  smoke: boolean,
): Promise<{ changed?: boolean; smoke?: boolean }> {
  if (space === "team") {
    const result = await api("tickets/" + t.id + "/review/smoke", "POST", { code, smoke });
    changed.value++;
    return result as { changed?: boolean; smoke?: boolean };
  }
  const current = demoReview(t);
  const row = current.cases.find((item) => item.code === code);
  if (!row) throw Error("用例不存在或已变化，请刷新后重试。");
  if (isSmoke(row.definition) === smoke) return { changed: false, smoke };
  const definition = { ...JSON.parse(JSON.stringify(row.definition)), 备注: smokeRemark(row.definition["备注"], smoke) };
  await decide(space, t, "edit", [{ code, token: row.token, definition }], false);
  return { changed: true, smoke };
}

export async function manualConfirmReview(space: Space, t: Ticket, note: string) {
  if (space === "team") {
    const result = await api("tickets/" + t.id + "/review/manual-confirm", "POST", { note });
    changed.value++;
    return result as { cases?: string[]; gaps?: number };
  }
  const current = demoReview(t);
  if (current.active) throw Error("请等待当前任务结束");
  const d = detail(t.id);
  const pending = current.cases.filter((row) => row.decision !== "approved");
  for (const row of pending) {
    d.approvals[row.code] = { token: row.token, decision: "approved", source: "manual-confirm" };
  }
  d.awaitingStart = Date.now();
  d.attempt = t.retryAt ?? t.created;
  write(t.id, d);
  return { cases: pending.map((row) => row.code), gaps: 0 };
}
export type TicketImportAction = "new" | "update" | "unchanged" | "merged" | "conflict" | "unmapped";
export type TicketImportRow = {
  location: string;
  code: string;
  title: string;
  priority: string;
  action: TicketImportAction;
  existingCode: string;
  featureIds: string[];
  reason: string;
  libraryMatch: boolean;
};
export type TicketImportPreview = {
  total: number;
  added: number;
  updated: number;
  skipped: number;
  merged: number;
  conflict: number;
  unmapped: number;
  token: string;
  rows: TicketImportRow[];
};
export type TicketImportResult = {
  added: number;
  updated: number;
  skipped: number;
  merged: number;
  linked: number;
  total: number;
  changedCodes: string[];
};
type DemoImportRow = TicketImportRow & { signature: string; definition: Definition };

function importFeatures(definition: Definition) {
  const values: string[] = [];
  for (const key of ["功能点编号", "功能点"]) {
    const raw = definition[key];
    if (Array.isArray(raw)) values.push(...raw.map((item) => String(item).trim()).filter(Boolean));
    else if (raw != null) values.push(...String(raw).split(/[,，、;；]/).map((item) => item.trim()).filter(Boolean));
  }
  return [...new Set(values)];
}

function demoImportPlan(t: Ticket, parsed: { location: string; definition: Definition }[], defaultFeatureId: string) {
  const current = demoReview(t);
  const nodes = current.functionTree?.nodes ?? [];
  if (defaultFeatureId && !nodes.some((node) => node.featureId === defaultFeatureId)) {
    throw Error(`所选功能点不存在：${defaultFeatureId}`);
  }
  const byId = new Map(nodes.map((node) => [node.featureId.toLowerCase(), node.featureId]));
  const byName = new Map(nodes.map((node) => [node.featurePoint.toLowerCase(), node.featureId]));
  const existing = new Map(current.cases.map((row) => [row.code, row]));
  const bySig = new Map<string, string>();
  for (const row of current.cases) bySig.set(token(row.definition), row.code);
  const seenCode = new Map<string, { signature: string; location: string; row: any }>();
  const seenSig = new Map<string, string>();
  const locations = new Map<string, string>();
  const rows: DemoImportRow[] = parsed.map(({ location, definition: raw }) => {
    const definition = { ...raw };
    const rawFeatures = importFeatures(raw);
    delete definition["功能点"];
    delete definition["功能点编号"];
    const tokens = rawFeatures.length ? rawFeatures : defaultFeatureId ? [defaultFeatureId] : [];
    const featureIds: string[] = [];
    const invalid: string[] = [];
    for (const value of tokens) {
      const match = byId.get(value.toLowerCase()) || byName.get(value.toLowerCase());
      if (match) featureIds.push(match);
      else invalid.push(value);
    }
    const uniqueFeatures = [...new Set(featureIds)];
    const firstNode = nodes.find((node) => node.featureId === uniqueFeatures[0]);
    if (firstNode) {
      if (!String(definition["测试模块"] ?? "").trim()) definition["测试模块"] = firstNode.featurePoint;
      if (!String(definition["需求依据"] ?? "").trim()) definition["需求依据"] = firstNode.sourceRef || firstNode.featurePoint;
    }
    const code = String(definition["用例编号"] ?? "").trim();
    const signature = token(definition);
    let action: TicketImportAction = "new";
    let existingCode = "";
    let reason = "";
    if (seenCode.has(code)) {
      const earlier = seenCode.get(code)!;
      if (earlier.signature === signature) {
        action = "unchanged";
        existingCode = code;
        earlier.row.featureIds = [...new Set([...earlier.row.featureIds, ...uniqueFeatures])];
        reason = `与${earlier.location}重复，已自动合并`;
      } else {
        action = "conflict";
        existingCode = code;
        reason = `用例编号与${earlier.location}重复但内容不同`;
      }
    } else if (seenSig.has(signature)) {
      action = "merged";
      existingCode = seenSig.get(signature)!;
      reason = `与${locations.get(existingCode) ?? existingCode}内容相同，复用已有用例`;
    } else if (existing.has(code)) {
      existingCode = code;
      const same = token(existing.get(code)!.definition) === signature;
      action = same ? "unchanged" : "update";
      reason = same ? "当前提测单已有完全相同用例" : "用例编号已存在，确认后更新为待评审版本";
    } else if (bySig.has(signature)) {
      action = "merged";
      existingCode = bySig.get(signature)!;
      reason = "内容与当前提测单已有用例相同，复用已有编号";
    }
    if (invalid.length || !uniqueFeatures.length) {
      if (action !== "conflict") action = "unmapped";
      reason = `${reason ? reason + "；" : ""}未匹配功能点：${invalid.join("、") || "未指定"}`;
    }
    const row: DemoImportRow = {
      location,
      code,
      title: String(definition["用例标题"] ?? code),
      priority: String(definition["优先级"] ?? ""),
      action,
      existingCode,
      featureIds: uniqueFeatures,
      reason,
      libraryMatch: false,
      signature,
      definition,
    };
    if (!seenCode.has(code)) seenCode.set(code, { signature, location, row });
    if (!seenSig.has(signature)) seenSig.set(signature, code);
    if (!locations.has(code)) locations.set(code, location);
    return row;
  });
  const counts = { new: 0, update: 0, unchanged: 0, merged: 0, conflict: 0, unmapped: 0 };
  for (const row of rows) counts[row.action as keyof typeof counts]++;
  const tokenValue = JSON.stringify([t.id, defaultFeatureId, counts, rows.map((row) => [row.code, row.signature, row.action, row.existingCode, row.featureIds])]);
  return { rows, counts, token: tokenValue };
}

export async function ticketImport(
  space: Space,
  t: Ticket,
  file: File,
  featureId = "",
  expected?: string,
): Promise<TicketImportPreview | TicketImportResult> {
  const data = new FormData();
  data.set("file", file);
  if (featureId) data.set("featureId", featureId);
  if (expected) data.set("token", expected);
  if (space === "team") {
    const result = await api(`tickets/${t.id}/review/import/${expected ? "confirm" : "preview"}`, "POST", data);
    if (expected) changed.value++;
    return result;
  }
  const parsed = await api("case-library/parse?allowDuplicates=true", "POST", data) as { rows: { location: string; definition: Definition }[] };
  const plan = demoImportPlan(t, parsed.rows, featureId);
  if (!expected) {
    return {
      total: plan.rows.length,
      added: plan.counts.new,
      updated: plan.counts.update,
      skipped: plan.counts.unchanged,
      merged: plan.counts.merged,
      conflict: plan.counts.conflict,
      unmapped: plan.counts.unmapped,
      token: plan.token,
      rows: plan.rows.slice(0, 200).map(({ definition: _definition, signature: _signature, ...row }) => row),
    };
  }
  if (expected !== plan.token) throw Error("用例或功能树已变化，请重新预览文件");
  const blocked = plan.rows.filter((row) => row.action === "conflict" || row.action === "unmapped");
  if (blocked.length) throw Error("导入文件仍有冲突或未匹配功能点");
  const d = detail(t.id);
  d.caseFeatures ??= {};
  for (const row of plan.rows) {
    if (row.action === "new" || row.action === "update") d.drafts[row.code] = row.definition;
    const target = row.action === "unchanged" || row.action === "merged" ? row.existingCode : row.code;
    for (const feature of row.featureIds) {
      d.caseFeatures[target] = [...new Set([...(d.caseFeatures[target] ?? []), feature])];
      if (row.action === "new" || row.action === "update") {
        d.approvals[row.code] = { token: token(row.definition), decision: "pending" };
      }
    }
  }
  write(t.id, d);
  return {
    added: plan.counts.new,
    updated: plan.counts.update,
    skipped: plan.counts.unchanged,
    merged: plan.counts.merged,
    linked: new Set(plan.rows.flatMap((row) => row.featureIds.map((feature) => `${row.existingCode || row.code}:${feature}`))).size,
    total: plan.rows.length,
    changedCodes: plan.rows.filter((row) => row.action === "new" || row.action === "update").map((row) => row.code),
  };
}
function targetOf(t: Ticket): Target {
  return {
    productId: t.productId!,
    environmentIds: t.environmentIds ?? [],
    version: t.version,
    testEnvironments: t.testEnvironments ?? [],
    target: t.target,
    product: t.product,
  };
}
export function primaryRef(t: Ticket) {
  return (
    "t" +
    Math.max(
      1,
      t.events.filter((e) => e.text === "示例提测单已进入队列").length,
    )
  );
}
export type DemoAcceptanceReport = {
  cases: Map<string, { status: string; sourceRef: string; resolution?: string; execution_status?: string }>;
  issues: Issue[];
  updated: number;
};

export function demoAcceptance(t: Ticket, report?: DemoAcceptanceReport): Acceptance {
  const book = demoCaseBook(t), d = detail(t.id), ref = primaryRef(t);
  const untracked = book.defects.filter(({record}) => !d.issues.some(i =>
    i.sources.some(s => s.ref === ref && s.code === record["用例编号"]))).length;
  const summary: Acceptance = {
    execution: t.status, state: "review", defects: d.issues.length + untracked,
    open: untracked, dismissed: 0, waived: 0, outstanding: 0,
  };
  const closed = new Map<string, string>();
  if (report) {
    report.issues = d.issues;
    report.updated = Math.max(report.updated, ...d.issues.map(issue => issue.events[0]?.at ?? 0),
      ...book.cases.flatMap(c => (c.manualPass ?? []).map(mark => mark.at ?? 0)));
  }
  let unknown = false, manual = false, retested = false;
  for (const issue of d.issues) {
    if (issue.state !== "closed") { summary.open++; continue; }
    const action = issue.events?.[0]?.action;
    if (action === "dismiss") summary.dismissed++;
    else if (action !== "close") { unknown = true; continue; }
    for (const source of issue.sources) {
      const key = source.ref + "/" + source.code;
      if (closed.get(key) !== "dismiss") closed.set(key, action);
    }
  }
  function check(batch: string, code: string, status?: string, waived = false) {
    if (status === "已通过") return;
    if (waived) summary.waived++;
    const action = status === "未通过" && closed.get(batch + "/" + code);
    if (action === "dismiss") manual = true;
    else if (action === "close") retested = true;
    else if (!waived) summary.outstanding++;
  }
  for (const c of book.cases) {
    const run = book.runs.find(r => r.mode === "execute" && r.updated >= t.updated && r.caseIds.includes(c.id)
      && !["queued", "running"].includes(r.status));
    const required = t.suiteInputs?.some(input => "LIB-" + input.revision === c.id);
    if (run || (t.resultSuite ?? t.suite) !== "smoke" || c.smoke || required) {
      const sourceRef = run ? "b" + run.id : ref;
      const status = c.outcome?.status;
      const waived = !!c.outcome?.manualAcceptance || Boolean(c.manualPass?.some(mark => !mark.issue));
      check(sourceRef, c.id, status, waived);
      if (report) {
        const action = status === "未通过" ? closed.get(sourceRef + "/" + c.id) : undefined;
        let resolution: string | undefined;
        if (action === "close") resolution = "缺陷修复复测验收通过";
        else if (action === "dismiss") resolution = "关联缺陷直接关闭";
        else if (waived && status !== "已通过") resolution = "用例人工通过";
        report.cases.set(c.id, { status: resolution ? "已通过" : status ?? "待执行", sourceRef,
          resolution, execution_status: resolution ? status ?? "待执行" : undefined });
      }
    }
    if (run && c.outcome?.status === "已通过" &&
      d.reports[ref]?.cases.some(row => row.code === c.id && ["未通过", "阻塞"].includes(row.outcome?.status ?? "")))
      retested = true;
  }
  for (const issue of d.issues) {
    const last = d.retests.find(r => r.issue === issue.id && r.created >= t.updated);
    for (const group of last?.groups ?? []) {
      for (const item of group.items)
        if (item.sources.some(s => s.kind !== "original")) check("b" + group.run, item.code, item.status);
    }
  }
  if (summary.open) summary.state = "repair";
  else if (["queued", "running"].includes(t.executionStatus ?? t.status) || book.activity?.executionBlock)
    summary.state = "pending";
  else if (!summary.outstanding && !unknown && !t.result?.counts?.pending) {
    if (manual) summary.state = "manual";
    else if (retested) summary.state = "retested";
    else if (summary.waived) summary.state = "manual";
    else if (t.status === "passed") summary.state = "passed";
  }
  return summary;
}

export function demoManualPass(t: Ticket, c: Case, ref: string, updated: number): Case["manualPass"] {
  if (c.outcome?.status !== "未通过") return;
  const linked = detail(t.id).issues.filter(issue => issue.sources.some(source => source.ref === ref && source.code === c.id));
  if (linked.some(issue => issue.state !== "closed")) return;
  const decisions = linked.flatMap(issue => {
    const event = issue.events[0];
    return event?.action === "dismiss" && event.at >= updated
      ? [{ issue: issue.number, at: event.at, remark: event.detail }] : [];
  });
  return decisions.length ? decisions : undefined;
}
export async function sourceReport(
  space: Space,
  t: Ticket,
  ref: string,
): Promise<Report> {
  if (space === "team")
    return api("tickets/" + t.id + "/report-cases/" + encodeURIComponent(ref));
  const stored = detail(t.id).reports[ref];
  if (stored) return stored;
  if (ref !== primaryRef(t)) return { ref, target: targetOf(t), cases: [] };
  return {
    ref,
    target: targetOf(t),
    cases: demoCases(t).flatMap((c) =>
      c.outcome
        ? [
            {
              code: c.id,
              definition: c.definition,
              sources: t.suiteInputs?.find(
                (i) => token(i.definition) === token(c.definition),
              )?.sources,
              signature: token(c.definition),
              outcome: c.outcome,
            },
          ]
        : [],
    ),
  };
}
export async function archiveDemo(t: Ticket) {
  await syncDemoIssues(t);
  const ref = primaryRef(t),
    report = await sourceReport("demo", t, ref),
    d = detail(t.id);
  if (report.cases.length && !d.reports[ref]) {
    d.reports[ref] = report;
    write(t.id, d);
  }
}
export async function saveCases(
  space: Space,
  c: Catalog,
  t: Ticket,
  r: Report,
  rows: ReportRow[],
  tags: string[],
) {
  if (!rows.length || rows.some((row) => !row.definition))
    throw Error("请选择有当批定义的用例");
  if (space === "team") {
    await api(
      "tickets/" +
        t.id +
        "/report-cases/" +
        encodeURIComponent(r.ref) +
        "/save",
      "POST",
      {
        choices: Object.fromEntries(
          rows.map((row) => [row.code, row.signature]),
        ),
        tags,
      },
    );
    changed.value++;
    return;
  }
  const b = seedLibrary(c, r.target.productId);
  for (const row of rows) {
    const versions = b.cases.filter(
      (v) => v.source.ticket === t.id && v.source.code === row.code,
    );
    const saved = b.cases.find((v) => token(v.definition) === row.signature);
    if (saved) {
      if (r.ref === "review") saved.approved = true;
      continue;
    }
    const id = next(b.cases.map((v) => v.id));
    b.cases.unshift({
      id,
      item: versions[0]?.item ?? id,
      version: next(versions.map((v) => v.version)),
      tags,
      source: { ticket: t.id, ref: r.ref, code: row.code },
      definition: row.definition!,
      terminals:
        r.target.testEnvironments?.map((e) => e.terminal ?? "web") ?? [],
    });
  }
  saveBook(r.target.productId, b);
}
export async function saveApproved(
  space: Space,
  c: Catalog,
  t: Ticket,
  rows: ReviewRow[],
) {
  if (!rows.length || rows.some((r) => r.decision !== "approved"))
    throw Error("请选择 QA 已确认的用例");
  if (space === "team") {
    await api("tickets/" + t.id + "/review/save", "POST", {
      choices: Object.fromEntries(rows.map((r) => [r.code, r.token])),
      tags: [],
    });
    changed.value++;
    return;
  }
  const current = demoReview(t);
  if (
    demoExecutionBlock(t) ||
    rows.some(
      (r) =>
        !current.cases.some(
          (v) =>
            v.code === r.code &&
            v.token === r.token &&
            v.decision === "approved",
        ),
    )
  )
    throw Error("用例或需求已变化，请重新确认");
  const cases = rows.map((r) => ({
    code: r.code,
    definition: r.definition,
    signature: token(r.definition),
    outcome: { case_id: r.code, status: "待执行" },
  }));
  await saveCases(
    space,
    c,
    t,
    { ref: "review", target: targetOf(t), cases },
    cases,
    [],
  );
}
export const issueStates: Record<string, string> = {
  draft: "待确认",
  open: "待分配",
  assigned: "待处理",
  ready: "待复测",
  retest: "复测中",
  verified: "待关闭",
  closed: "已关闭",
};
export const issueActions: Record<string, string[]> = {
  draft: ["confirm", "dismiss"],
  open: ["assign", "dismiss"],
  assigned: ["assign", "handle", "dismiss"],
  ready: ["retest", "dismiss"],
  retest: ["progress"],
  verified: ["close", "again", "dismiss"],
  closed: ["reopen"],
};
export function issueActionsFor(i: Pick<Issue, "state" | "manualCase" | "manualVerify">) {
  const actions = issueActions[i.state] ?? [];
  if (!i.manualCase && !i.manualVerify) return actions;
  if (i.state === "ready") return actions.map(action => action === "retest" ? "manualVerify" : action);
  if (i.state === "verified") return actions.filter(action => action !== "again");
  return actions;
}
export function dismissedFrom(i: Issue) {
  const last = i.events[0];
  return i.state === "closed" && last?.action === "dismiss"
    ? last.previous
    : undefined;
}
export function reopenState(i: Issue) {
  return dismissedFrom(i) ?? (i.handler ? "assigned" : "open");
}
export const actionNames: Record<string, string> = {
  detail: "缺陷详情",
  confirm: "确认缺陷",
  assign: "分配处理人",
  handle: "缺陷处理",
  retest: "发起复测",
  manualVerify: "人工复测通过",
  progress: "查看复测进度",
  close: "关闭缺陷",
  dismiss: "直接关闭",
  again: "再次复测",
  reopen: "重新打开",
  report: "登记缺陷",
};
export type IssueChange = {
  action: string;
  handler?: string;
  resolution?: string;
  fixVersion?: string;
  remark?: string;
  record?: Record<string, string>;
  external?: string;
};
export const batchIssueActions = ["confirm", "assign", "handle", "dismiss"] as const;
export type BatchIssueAction = typeof batchIssueActions[number];
function issueDefaults(t: Ticket, id: number) {
  return {
    number:
      "QA-" +
      String(t.id).padStart(4, "0") +
      "-MAN-" +
      String(id).padStart(3, "0"),
    revision: 0,
    events: [] as IssueEvent[],
    handler: "",
    resolution: "",
    fixVersion: "",
  };
}
function transition(
  i: Issue,
  actor: string,
  action: string,
  state: string,
  note: string,
) {
  i.events.unshift({
    at: Date.now(),
    actor,
    action,
    previous: i.state,
    state,
    detail: note,
  });
  i.state = state;
  i.revision++;
}
const demoTimers = new Map<number, number>();
async function syncDemoIssues(t: Ticket) {
  const ref = primaryRef(t),
    raw = demoCaseBook(t).defects[0]?.record;
  const report = raw ? await sourceReport("demo", t, ref) : undefined;
  const d = detail(t.id);
  let dirty = false;
  for (const [index, i] of d.issues.entries()) {
    if (!i.events) {
      d.issues[index] = { ...issueDefaults(t, i.id), ...i };
      dirty = true;
    }
  }
  if (raw && report) {
    const code = String(raw["用例编号"]);
    const related = d.issues.find((i) =>
      i.sources.some((x) => x.code === code && x.ref === ref),
    );
    if (!related) {
      const id = next(d.issues.map((i) => i.id));
      d.issues.unshift({
        ...issueDefaults(t, id),
        id,
        number: String(raw["缺陷编号"]),
        originRef: ref,
        productId: report.target.productId,
        state: "draft",
        sources: [{ ref, code }],
        external: "",
        record: {
          title: raw["标题"],
          severity: raw["严重程度"],
          preconditions: report.cases.find((c) => c.code === code)
            ?.definition?.["前置条件"],
          version: report.target.version,
          environments: report.target.testEnvironments,
          environmentIds: report.target.environmentIds,
          steps: raw["复现步骤"],
          actual: raw["实际结果"],
          expected: raw["预期结果"],
          evidence: raw["证据"],
          data: raw["测试数据/记录"],
          environment: raw["环境/版本"],
          reporter: "平台",
        },
      });
      d.reports[ref] = report;
      dirty = true;
    } else if (!related.originRef) {
      related.originRef = ref;
      related.number = String(raw["缺陷编号"]);
      dirty = true;
    }
  }
  const pending = d.pendingRetest;
  if (pending) {
    const delay = pending.end - Date.now();
    if (delay > 0 && !demoTimers.has(t.id)) {
      demoTimers.set(
        t.id,
        window.setTimeout(() => {
          demoTimers.delete(t.id);
          void syncDemoIssues(t);
        }, delay + 20),
      );
    } else if (delay <= 0) {
      const { batch, reports } = pending;
      const issue = d.issues.find((i) => i.id === batch.issue);
      if (issue?.state === "retest") {
        d.retests = d.retests.map((b) => (b.id === batch.id ? batch : b));
        for (const r of reports) d.reports[r.ref] = r;
        const state =
          batch.original === "已通过"
            ? "verified"
            : batch.original === "未通过"
              ? "assigned"
              : "ready";
        transition(
          issue,
          "系统",
          "result",
          state,
          "复测 #" + batch.id + " · 原失败用例" + batch.original,
        );
        if (state === "verified" && issue.manual) {
          for (const source of issue.sources) {
            recordDemoManualOutcome(t, source.code, {
              case_id: source.code,
              status: "已通过",
              actual_result: "复测 #" + batch.id + " 通过",
              reason: "",
              manual: true,
            });
          }
        }
      }
      delete d.pendingRetest;
      dirty = true;
    }
  }
  if (dirty) write(t.id, d);
  return d;
}
export async function issueBook(space: Space, t: Ticket): Promise<IssueBook> {
  if (space === "team") return api("tickets/" + t.id + "/quality");
  const d = await syncDemoIssues(t);
  const refs = [...new Set([primaryRef(t), ...Object.keys(d.reports)])];
  return {
    issues: d.issues,
    retests: d.retests,
    reports: refs.map((ref) => ({
      ref,
      label: (ref[0] === "t" ? "提测执行 #" : "用例批次 #") + ref.slice(1),
    })),
  };
}
export async function draft(
  space: Space,
  t: Ticket,
  report: Report,
  row: ReportRow,
  link?: number,
) {
  if (space === "team") {
    const x = await api("tickets/" + t.id + "/issues", "POST", {
      ref: report.ref,
      code: row.code,
      link,
    });
    changed.value++;
    return x.id;
  }
  const d = await syncDemoIssues(t),
    prior = d.issues.find((i) =>
      i.sources.some((s) => s.ref === report.ref && s.code === row.code),
    );
  if (prior) return prior.id;
  if (row.outcome.status !== "未通过") throw Error("请选择失败用例");
  const retest = d.retests.find((b) =>
    b.groups.some((g) => "b" + g.run === report.ref),
  );
  const parent = retest?.issue;
  if (
    parent &&
    retest?.groups
      .find((g) => "b" + g.run === report.ref)
      ?.items.some(
        (item) =>
          item.code === row.code &&
          item.sources.some((s) => s.kind === "original"),
      )
  )
    return parent;
  const issue = link ? d.issues.find((i) => i.id === link) : undefined;
  if (
    link &&
    (!issue ||
      issue.productId !== report.target.productId ||
      ["closed", "retest"].includes(issue.state))
  )
    throw Error("请选择同产品的未关闭缺陷");
  const def = row.definition ?? {};
  const id = next(d.issues.map((i) => i.id));
  const entry: Issue = issue ?? {
    ...issueDefaults(t, id),
    id,
    originRef: report.ref,
    productId: report.target.productId,
    state: "draft",
    parent,
    external: "",
    sources: [],
    record: {
      title: def["用例标题"],
      severity: "待评估",
      data: def["测试数据"],
      environmentIds: report.target.environmentIds,
      version: report.target.version,
      environments: report.target.testEnvironments,
      preconditions: def["前置条件"],
      steps: def["操作步骤"],
      expected: def["预期结果"],
      actual: row.outcome.actual_result,
      evidence: row.outcome.evidence,
    },
  };
  entry.sources.push({ ref: report.ref, code: row.code });
  if (issue)
    transition(
      issue,
      "admin",
      "link",
      issue.state === "verified"
        ? issue.handler
          ? "ready"
          : "open"
        : issue.state,
      "关联失败用例 " + row.code,
    );
  if (!issue) d.issues.unshift(entry);
  d.reports[report.ref] = report;
  write(t.id, d);
  return entry.id;
}

export type ManualIssueInput = {
  requestId: string;
  title: string;
  preconditions: string;
  steps: string;
  expected: string;
  actual: string;
  data: string;
  severity: string;
  severityReason: string;
  evidenceNote: string;
};

export async function createManualIssue(
  space: Space,
  t: Ticket,
  c: Case,
  input: ManualIssueInput,
  images: File[] = [],
) {
  if (space === "team") {
    const payload = { ...input, code: c.id };
    let body: FormData | typeof payload = payload;
    if (images.length) {
      const form = new FormData();
      form.append("issue", JSON.stringify(payload));
      for (const image of images) form.append("image", image);
      body = form;
    }
    const result = await api("tickets/" + t.id + "/manual-issues", "POST", body);
    changed.value++;
    return result as { id: number; number: string; state: string };
  }

  if (t.status === "queued" || t.status === "running")
    throw Error("本提测单正在排队或执行，请等任务结束后再登记");
  const productId = t.productId;
  if (!productId) throw Error("本提测单尚未关联所属产品，请先补齐产品信息");
  const d = await syncDemoIssues(t);
  const id = next(d.issues.map(issue => issue.id));
  const number = issueDefaults(t, id).number;
  const evidence = [
    input.evidenceNote.trim(),
    ...images.map(image => "缺陷截图/" + image.name),
  ].filter(Boolean).join("\n");
  d.issues.unshift({
    ...issueDefaults(t, id),
    id,
    number,
    originRef: primaryRef(t),
    productId,
    state: "draft",
    external: "",
    manual: true,
    manualCase: c.manual,
    sources: [{ ref: primaryRef(t), code: c.id, manual: true, manualCase: c.manual }],
    events: [{
      at: Date.now(),
      actor: "示例 QA",
      action: "report",
      detail: `登记缺陷 · 关联用例 ${c.id}`,
      previous: "",
      state: "draft",
    }],
    record: {
      module: c.definition["测试模块"] ?? "",
      title: input.title,
      version: t.version,
      environments: t.testEnvironments ?? [],
      environmentIds: t.environmentIds ?? [],
      steps: input.steps,
      preconditions: input.preconditions,
      expected: input.expected,
      actual: input.actual,
      evidence,
      data: input.data,
      severity: input.severity,
      severityReason: input.severityReason,
      reporter: "平台",
    },
  });
  write(t.id, d);
  recordDemoManualOutcome(t, c.id, {
    case_id: c.id,
    status: "未通过",
    actual_result: input.actual,
    expected_result: input.expected,
    reason: `手工登记缺陷 ${number}`,
    evidence: images.map(image => "缺陷截图/" + image.name),
    manual: true,
  });
  changed.value++;
  return { id, number, state: "draft" };
}

export async function confirmIssueIntake(
  space: Space,
  t: Ticket,
  intakeId: number,
  items: IntakeDraft[],
  reporter = "平台",
): Promise<{ issues: ConfirmedIssue[]; alreadyConfirmed: boolean }> {
  if (space === "team") {
    const result = await api("tickets/" + t.id + "/issue-intakes/" + intakeId + "/confirm", "POST", { items });
    changed.value++;
    return result as { issues: ConfirmedIssue[]; alreadyConfirmed: boolean };
  }
  const productId = t.productId;
  if (!productId) throw Error("本提测单尚未关联所属产品，请先补齐产品信息");
  const d = await syncDemoIssues(t);
  const base = Math.max(0, ...d.issues.map(issue => issue.id));
  const at = Date.now();
  const created = items.map((item, index): Issue => {
    const id = base + index + 1;
    const defaults = issueDefaults(t, id);
    return {
      ...defaults,
      id,
      originRef: primaryRef(t),
      productId,
      state: "draft",
      external: "",
      manual: true,
      manualVerify: true,
      ai: true,
      sources: [],
      events: [{
        at,
        actor: "示例 AI",
        action: "report",
        detail: "AI 根据粘贴文案登记缺陷",
        previous: "",
        state: "draft",
      }],
      record: {
        module: item.module || "未归类",
        title: item.title,
        version: t.version,
        environments: t.testEnvironments ?? [],
        environmentIds: t.environmentIds ?? [],
        steps: item.steps,
        preconditions: item.preconditions,
        expected: item.expected,
        actual: item.actual,
        evidence: item.evidenceNote,
        data: item.data,
        severity: item.severity,
        severityReason: item.severityReason,
        reporter,
        origin: "ai-text",
        sourceText: item.sourceText,
        intakeId,
      },
    };
  });
  d.issues.unshift(...created);
  write(t.id, d);
  changed.value++;
  return {
    issues: created.map((issue) => ({ id: issue.id, number: issue.number })),
    alreadyConfirmed: false,
  };
}
export async function updateIssue(
  space: Space,
  t: Ticket,
  i: Issue,
  body: IssueChange,
) {
  if (space === "team") {
    await api("tickets/" + t.id + "/issues/" + i.id, "POST", {
      ...body,
      revision: i.revision,
    });
    changed.value++;
    return;
  }
  const d = await syncDemoIssues(t);
  applyDemoIssue(t, d, i, body);
  write(t.id, d);
}

export async function updateIssues(
  space: Space, t: Ticket, issues: Issue[], body: IssueChange & { action: BatchIssueAction },
) {
  if (space === "team") {
    await api("tickets/" + t.id + "/issues/batch", "POST", {
      ...body,
      issues: issues.map(({ id, revision }) => ({ id, revision })),
    });
    changed.value++;
    return;
  }
  const d = await syncDemoIssues(t);
  for (const i of issues) {
    try {
    applyDemoIssue(t, d, i, body);
    } catch (e) {
      throw Error(i.number + "：" + (e as Error).message + "。本批未提交任何修改。");
    }
  }
  write(t.id, d);
}

function applyDemoIssue(t: Ticket, d: DemoTicket, i: Issue, body: IssueChange) {
  const r = d.issues.find((x) => x.id === i.id);
  const { action, record, external } = body;
  if (
    !r ||
    i.revision !== r.revision ||
    !issueActionsFor(r).includes(action)
  )
    throw Error("缺陷已更新，请刷新后重试");
  let note = actionNames[action],
    state = r.state;
  if (action === "confirm") {
    const oldSeverity = text(r.record.severity) || "待评估";
    for (const k of [
      "title",
      "steps",
      "actual",
      "expected",
      "preconditions",
      "evidence",
      "data",
      "severity",
      "severityReason",
    ])
      if (record?.[k] !== undefined) r.record[k] = record[k].trim();
    if (
      !["title", "steps", "expected", "actual"].every((k) =>
        text(r.record[k]).trim(),
      )
    )
      throw Error("请补齐标题、复现步骤、预期与实际结果");
    const newSeverity = text(r.record.severity) || "待评估";
    if (newSeverity !== oldSeverity && !["致命", "严重", "一般", "轻微"].includes(newSeverity))
      throw Error("严重程度仅允许致命、严重、一般、轻微");
    if (newSeverity === "待评估") throw Error("请评估缺陷严重程度");
    if (newSeverity !== oldSeverity && !text(r.record.severityReason).trim()) throw Error("请填写严重程度判定依据");
    if (newSeverity !== oldSeverity) note += ` · 严重程度 ${oldSeverity} → ${newSeverity} · ${text(r.record.severityReason)}`;
    r.external = external?.trim() ?? r.external;
    state = "open";
  } else if (action === "assign") {
    const handler = body.handler?.trim();
    if (!handler) throw Error("请填写处理人");
    if (handler === r.handler) throw Error("请指定不同的处理人");
    note =
      (r.handler ? "由 " + r.handler + " 重新分配给 " : "分配给 ") + handler;
    r.handler = handler;
    state = "assigned";
  } else if (action === "handle") {
    if (!r.handler || !body.resolution?.trim())
      throw Error("请先分配处理人并填写修复说明");
    r.resolution = body.resolution.trim();
    r.fixVersion = body.fixVersion?.trim() ?? "";
    note =
      "登记 " +
      r.handler +
      " 的修复说明 · " +
      r.resolution +
      (r.fixVersion ? " · 修复版本 " + r.fixVersion : "");
    state = "ready";
  } else if (action === "close") {
    if (r.manualCase) {
      if (r.events[0]?.action !== "manualVerify") throw Error("请先登记人工复测通过");
      note = "确认人工复测结果并关闭缺陷";
    } else {
      const batch = d.retests.find((b) => b.issue === i.id);
      const passed = batch?.groups.flatMap((g) =>
        g.items
          .filter((item) => item.status === "已通过")
          .flatMap((item) => item.sources.filter((s) => s.kind === "original")),
      );
      if (
        batch?.original !== "已通过" ||
        !r.sources.length ||
        r.sources.some(
          (src) => !passed?.some((s) => s.ref === src.ref && s.code === src.code),
        )
      )
        throw Error("原缺陷尚未完整复测通过");
      note = "确认复测结果并关闭缺陷";
    }
    state = "closed";
  } else if (action === "manualVerify") {
    if (!r.manualCase) throw Error("自动执行用例请发起复测");
    note = "人工复测通过（手动执行用例）";
    state = "verified";
  } else if (action === "dismiss") {
    note = "直接关闭（非缺陷）";
    state = "closed";
  } else if (action === "reopen") {
    note = "重新打开缺陷";
    state = reopenState(r);
  } else throw Error("当前状态不允许此操作");
  transition(
    r,
    "admin",
    action,
    state,
    note + (body.remark?.trim() ? " · 备注 " + body.remark.trim() : ""),
  );
  if (r.manualCase && action === "manualVerify") {
    for (const source of r.sources) {
      recordDemoManualOutcome(t, source.code, {
        case_id: source.code,
        status: "已通过",
        actual_result: body.remark?.trim() || "人工复测通过",
        reason: "",
        manual: true,
      });
    }
  } else if (r.manualCase && action === "reopen") {
    for (const source of r.sources) {
      recordDemoManualOutcome(t, source.code, {
        case_id: source.code,
        status: "未通过",
        actual_result: text(r.record.actual) || "复测发现问题",
        reason: "缺陷 " + r.number + " 已重新打开",
        manual: true,
      });
    }
  }
}
export async function startRetest(
  space: Space,
  c: Catalog,
  t: Ticket,
  issue: Issue,
  requestId: string,
  scope: string,
  targets: TargetInput[],
  simulated = "已通过",
) {
  if (space === "team") {
    const r = await api(
      "tickets/" + t.id + "/issues/" + issue.id + "/retests",
      "POST",
      { requestId, scope, targets, revision: issue.revision },
    );
    changed.value++;
    return r.id;
  }
  const d = detail(t.id),
    signature = JSON.stringify([issue.id, scope, targets, simulated]),
    existing = d.requests[requestId];
  if (existing) {
    if (signature !== existing.signature) throw Error("请求范围已变化");
    return existing.id;
  }
  const saved = d.issues.find((i) => i.id === issue.id);
  if (
    !saved ||
    saved.revision !== issue.revision ||
    !["ready", "verified"].includes(saved.state) ||
    !saved.sources.length
  )
    throw Error("仅待复测或待关闭的缺陷可发起复测");
  if (d.pendingRetest || ["running", "queued"].includes(t.status))
    throw Error("本单已有任务，请等待完成");
  const reports: Report[] = [];
  if (new Set(targets.map((g) => g.productId)).size !== targets.length)
    throw Error("每个产品只能设置一个执行目标");
  if (demoExecutionBlock(t)) throw Error(demoExecutionBlock(t));
  if (!targets.some((g) => g.productId === issue.productId) || !scope.trim())
    throw Error("请选择原产品并填写改动范围");
  const id = next(d.retests.map((x) => x.id)),
    groups: Retest["groups"] = [];
  for (const [n, g] of targets.entries()) {
    const product = c.products.find(
      (p) => p.id === g.productId && p.projectId === t.projectId && p.enabled,
    );
    const envs = c.environments.filter(
      (e) =>
        e.enabled &&
        e.productId === g.productId &&
        g.environmentIds.includes(e.id),
    );
    if (
      !product ||
      !envs.length ||
      envs.length !== g.environmentIds.length ||
      !g.version.trim()
    )
      throw Error("请分别填写每个产品的修复版本与环境");
    const selected: Choice[] = [];
    if (g.productId === issue.productId)
      for (const src of issue.sources) {
        const origin = d.reports[src.ref]?.cases.find(
          (r) => r.code === src.code,
        );
        if (!origin?.definition) throw Error("缺少原失败定义");
        selected.push({
          definition: origin.definition,
          revision: 0,
          sources: [{ kind: "original", ref: src.ref, code: src.code }],
        });
      }
    selected.push(
      ...choices(seedLibrary(c, g.productId), g.suiteIds, g.revisionIds),
    );
    if (!selected.length) throw Error("关联产品至少选择一条回归用例");
    checkDemoCaseTypes(t.kind, selected);
    const unique = new Map<string, Choice>();
    for (const item of selected) {
      if (item.approved === false)
        throw Error("回归用例尚未完成评审，请在提测单完成评审并将该版本入库");
      const k = token(item.definition);
      if (unique.has(k)) unique.get(k)!.sources.push(...item.sources);
      else unique.set(k, item);
    }
    const target = {
      ...g,
      product: product.name,
      testEnvironments: envs,
      target: envs[0].entry,
    };
    const run = 100000 + id * 100 + n,
      report: Report = { ref: "b" + run, target, cases: [] };
    const items = [...unique.values()].map((v, index) => {
      const def = v.definition,
        code = report.cases.some((x) => x.code === def["用例编号"])
          ? "RT-" + index
          : def["用例编号"];
      const failed =
        product.id === c.demoInventoryId &&
        def["用例标题"] === "库存展示" &&
        !v.sources.some((s) => s.kind === "original");
      const status = v.sources.some((s) => s.kind === "original")
        ? simulated === "阻塞"
          ? "阻塞"
          : simulated === "未通过"
            ? "未通过"
            : "已通过"
        : failed
          ? "未通过"
          : "已通过";
      report.cases.push({
        code,
        definition: { ...def, 用例编号: code },
        sources: v.sources,
        signature: token(def),
        outcome: {
          case_id: code,
          status,
          expected_result: text(def["预期结果"]),
          actual_result:
            status === "阻塞"
              ? "示例复测环境不可用"
              : !failed && status === "未通过"
                ? "示例复测仍未满足预期"
                : failed
                  ? "示例库存详情显示 9 件，变更后的可售库存为 10 件。"
                  : text(def["预期结果"]),
          evidence: "示例环境回查记录 DEMO-SKU",
        },
      });
      return {
        code,
        title: def["用例标题"],
        signature: token(def),
        sources: v.sources,
        status,
      };
    });
    reports.push(report);
    groups.push({
      run,
      target,
      items,
      status: items.some((i) => i.status === "未通过")
        ? "failed"
        : items.some((i) => i.status === "阻塞")
          ? "blocked"
          : "passed",
    });
  }
  const all = groups.flatMap((g) => g.items),
    original = all.filter((x) => x.sources.some((s) => s.kind === "original"));
  const regression = all.filter((x) =>
    x.sources.some((s) => s.kind !== "original"),
  );
  const status = (rows: typeof all) =>
    rows.some((r) => r.status === "未通过")
      ? "未通过"
      : rows.some((r) => r.status === "阻塞")
        ? "阻塞"
        : rows.length
          ? "已通过"
          : "未选择";
  const batch = {
    id,
    issue: issue.id,
    created: Date.now(),
    scope,
    groups,
    original: status(original),
    regression: status(regression),
    overall: status(all),
  };
  d.pendingRetest = { batch, reports, end: Date.now() + 3500 };
  d.retests.unshift({
    ...batch,
    original: "执行中",
    regression: regression.length ? "执行中" : "未选择",
    overall: "执行中",
    groups: groups.map((g) => ({
      ...g,
      status: "running",
      items: g.items.map((x) => ({ ...x, status: "执行中" })),
    })),
  });
  transition(
    saved,
    "admin",
    "retest",
    "retest",
    "发起复测 #" + id + " · " + scope,
  );
  d.requests[requestId] = { id, signature };
  write(t.id, d);
  return id;
}
