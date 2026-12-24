import type { Execution } from "./catalog";
import {
  gitAddress,
  type Auth,
  type Attachment,
  type Upload,
  type DatabaseSummary,
} from "./materials";

export const states = {
  queued: "待执行",
  running: "执行中",
  passed: "已通过",
  failed: "未通过",
  blocked: "已阻塞",
} as const;
export type Status = keyof typeof states;
export const suites = { regression: "完整回归", smoke: "仅跑冒烟" } as const;
export type TestSuite = keyof typeof suites;
export const ticketStates = {
  queued: states.queued,
  running: states.running,
  passed: states.passed,
  smoke_passed: "冒烟通过",
  regression_passed: "完整测试通过",
  failed: states.failed,
  smoke_failed: "冒烟未通过",
  regression_failed: "完整测试未通过",
  blocked: states.blocked,
} as const;
export type TicketFilter = keyof typeof ticketStates | "all" | "draft";
export function ticketStatus(status: Status, suite?: TestSuite | null) {
  return suite && (status === "passed" || status === "failed") ? `${suite}_${status}` as const : status;
}
export const testTypes = {
  ui: "页面测试",
  api: "接口测试",
  stress: "压力测试",
} as const;
export const ticketSections = { details: "提测信息", environment: "测试环境", questions: "需求答疑", cases: "测试用例", defects: "缺陷报告", runs: "执行批次", report: "执行报告", ai: "AI 对话" } as const;
export type TicketSection = keyof typeof ticketSections;
export type Space = "demo" | "team";
export type TestAccount = {
  environmentId?: number | null;
  username: string;
  password: string;
  role: string;
  organization: string;
};
export type RepositoryUpdate = { ticketId: number; gitRepo: string; gitRef: string };
export type Fields = {
  title: string;
  project: string;
  projectId?: number;
  productId?: number;
  product?: string;
  environmentIds?: number[];
  auxiliaryEnvironmentIds?: number[];
  suiteIds?: number[];
  suiteInputs?: import("./quality").Choice[];
  testEnvironments?: import("./catalog").Entry[];
  regressionScope?: string;
  agentId?: number;
  version: string;
  target: string;
  scope: string;
  owner: string;
  submitterId?: number;
  suite: TestSuite;
  designScope?: "full";
  designSupplementStatus?: Status | null;
  kind: keyof typeof testTypes | "mixed";
  stress?: { concurrency: number; requests: number };
  requirements: string;
  gitRepo?: string;
  gitRef?: string;
  prototypeUrl?: string;
  apiDocUrl?: string;
  apiAuth?: Auth;
  testLogins?: TestAccount[];
  attachments?: Attachment[];
};
export type WorkflowStep = {
  name: string;
  state: "pending" | "in_progress" | "blocked" | "done";
};
export type RunEvent = {
  at: number;
  text: string;
  workflow?: { run: string; batch: number; steps: WorkflowStep[] };
};
export type Counts = {
  total: number;
  passed: number;
  failed: number;
  blocked: number;
  pending: number;
};
export const fileTypes = {
  html: ["report.html", "HTML 报告", "text/html"],
  json: ["case_reconciliation.json", "用例对账 JSON", "application/json"],
  xlsx: [
    "test_cases.xlsx",
    "用例 Excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  ],
  zip: ["evidence.zip", "截图与证据", "application/zip"],
} as const;
export type FileKind = keyof typeof fileTypes;
export type Result = {
  counts?: Counts;
  note: string;
  files: FileKind[];
  runId?: string;
  awaitingQA?: boolean;
};
export type Submitter = { id: number; username: string; displayName: string; enabled?: boolean; roleId?: number; roleName?: string; manageable?: boolean };
export const reviewPreflightLabels = {
  awaiting_start: "用例已评审，待开始测试",
  checking: "执行前检查中", manual: "待人工核验环境", failed: "执行前检查未通过",
} as const;
export type ReviewPreflightState = keyof typeof reviewPreflightLabels;
export type ReviewPreflight = {
  state: ReviewPreflightState;
  revision: string;
  checks: { id?: number; name: string; state: "passed" | "manual" | "failed"; detail: string; href?: string }[];
};
export type DataPreparationState = "preparing" | "ready" | "blocked";
export type DataPreparation = Record<DataPreparationState, number>;
export type DataPreparationRow = {
  supplement?: string;
  code: string; title: string; state: DataPreparationState; reason: string;
};
export type Ticket = Fields & {
  submissionType?: "standard" | "regression";
  sourceTicketId?: number;
  regression?: {total:number;smoke:number;manual:number};
  relatedRegressions?: {id:number;status:Status;version:string;created:number;title:string}[];
  simulationKey?:string;
  inheritedCases?: import("./casework").Case[];
  inheritedReview?: import("./casework").Review;
  submitter?: Submitter;
  id: number;
  status: Status;
  executionStatus?: Status;
  resultSuite?: TestSuite | null;
  acceptance?: Acceptance;
  smokeOutcome?: "passed" | "failed" | "blocked";
  requirementQa?: RequirementQa;
  reviewPreflight?: ReviewPreflight | null;
  reviewPreflightState?: ReviewPreflightState | null;
  progress?: StageSnapshot;
  preparationScope?: {total:number; exempt:string[]; otherBlocked:string[]} | null;
  dataPreparation?: DataPreparation | null;
  demoDataPreparation?: DataPreparationRow[];
  dispatch?: {phase: string; reason: string; blocker: number | null} | null;
  created: number;
  updated: number;
  events: RunEvent[];
  result?: Result;
  simulation?: boolean;
  qualityReview?: boolean;
  retryAt?: number;
  continuedAt?: number;
  pausedElapsed?: number;
  execution?: Execution;
  databases?: DatabaseSummary[];
  hasTestLogin?: boolean;
  testLoginCount?: number;
  accountSource?: "environment";
  testAccounts?: {index:number;role:string;organization:string;environmentId?:number}[];
};
export type RunnerInfo = { online: boolean; seen: number; name: string };
export type StageSnapshot = {
  stage: string;
  detail: string;
  summary?: string;
  metric?: { completed: number; total: number; unit: string };
};
export const acceptanceStates = {
  pending: "待验收", repair: "待修复", review: "待人工验收",
  passed: "验收通过", manual: "人工验收通过", retested: "复测通过",
} as const;
export type Acceptance = {
  state: keyof typeof acceptanceStates;
  execution: Status;
  defects: number;
  open: number;
  dismissed: number;
  waived: number;
  outstanding: number;
};
export type TicketStatusDisplay = Pick<Ticket, "status" | "resultSuite" | "acceptance" | "smokeOutcome" | "requirementQa" | "reviewPreflight" | "reviewPreflightState" | "progress" | "result"> & {
  suite: TestSuite | null;
};
type ExecutionPreflight = { projectId: number; productId: number; agentId: number; environments: { id: number; name: string }[] };
export type ExecutionOptions = {
  regression?: import("./regression").RegressionOptions | {reason:string};
  target: string; label: string; status: Status; canResume: boolean; reason: string; active: boolean;
  smokeRetry?: { target: string; kept: number; remaining: number; fullRegression: boolean; preflight?: ExecutionPreflight } | null;
  manualRegression?: boolean;
  reviewBatch?: number; description?: string;
  preflight?: ExecutionPreflight;
};
export type ExecutionMode = "new" | "continue" | "retry-smoke";
export type RequirementQa = { awaitingReply: number; reviewPending: boolean };
export function qaProgress(qa: RequirementQa) {
  return qa.awaitingReply ? `需求答疑 · ${qa.awaitingReply} 项待回复` : "需求答疑 · 回复待评审";
}
export type TicketRow = Pick<
  Ticket,
  | "id"
  | "title"
  | "project"
  | "version"
  | "owner"
  | "created"
  | "updated"
  | "dispatch"
  | "status"
  | "resultSuite"
  | "designSupplementStatus"
  | "sourceTicketId"
  | "submissionType"
  | "reviewPreflightState"
> & { kind: Ticket["kind"] | null; smokeOutcome?: "passed" | "failed" | "blocked"; suite: TestSuite | null; requirementQa?: RequirementQa; agentName?: string | null; progress?: StageSnapshot; acceptance?: Acceptance; stopTarget?: string | null; queueOnly?: boolean; resumable?: boolean };
export type Dashboard = {
  counts: Record<string, number>;
  days: { day: string; submitted: number; finished: number }[];
};
export type TicketDraft = Omit<Fields, "kind"> & { kind: Fields["kind"] | "" };
export const blank: TicketDraft = {
  title: "",
  project: "",
  projectId: undefined,
  productId: undefined,
  environmentIds: [],
  suiteIds: [],
  regressionScope: "",
  agentId: undefined,
  version: "",
  target: "",
  scope: "",
  owner: "",
  suite: "regression",
  kind: "",
  stress: undefined,
  requirements: "",
  prototypeUrl: "",
  gitRepo: "",
  gitRef: "",
  apiDocUrl: "",
  apiAuth: undefined,
  attachments: [],
};
export function formatId(id: number) {
  return "QA-" + String(id).padStart(4, "0");
}
const ticketTime = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
  timeZone: "Asia/Shanghai",
});
export function formatTicketTime(timestamp: number) {
  return ticketTime.format(timestamp);
}
export function ticketSubmission(submission: string, fields: Fields, uploads: Upload[], draft?: import("./ticketDraft").DraftSubmission) {
  const { attachments, project, ...data } = fields;
  const payload = {
    submission,
    draft,
    fields: { ...data, ...(data.projectId ? {} : { project }), target: "",
      attachmentIds: (attachments ?? []).map(attachment => attachment.id) },
  };
  if (!uploads.length) return payload;
  const form = new FormData();
  form.append("submission", JSON.stringify(payload));
  uploads.forEach(upload => form.append(upload.role, upload.file));
  return form;
}

export function validateFields(source: unknown): Fields {
  const raw = (source ?? {}) as Record<string, unknown>;
  const field = (key: string, label: string, max: number, optional = false) => {
    const value =
      typeof raw[key] === "string" ? (raw[key] as string).trim() : "";
    if (!value && !optional) throw new Error("请填写" + label);
    if (value.length > max) throw new Error(label + "超出字数限制");
    return value;
  };
  const url = (key: string, label: string, optional = false) => {
    const value = field(key, label, 2000, optional);
    if (!value) return "";
    try {
      const link = new URL(value);
      if (
        ["http:", "https:"].includes(link.protocol) &&
        !link.username &&
        !link.password
      )
        return link.href;
    } catch {}
    throw new Error(label + "需要填写完整的 HTTP 或 HTTPS 地址");
  };
  if (
    !Object.hasOwn(suites, String(raw.suite)) ||
    !Object.hasOwn(testTypes, String(raw.kind))
  )
    throw new Error("请选择执行范围和测试类型");
  let stress: Fields["stress"];
  if (raw.kind === "stress") {
    const config = raw.stress as Fields["stress"];
    if (!config || !Number.isInteger(config.concurrency) || config.concurrency < 1 || config.concurrency > 50)
      throw new Error("并发数请填写 1 至 50 的整数");
    if (!Number.isInteger(config.requests) || config.requests < config.concurrency || config.requests > 10000)
      throw new Error("每个场景的请求总数须为整数，至少等于并发数，最多 10000 次");
    if (!raw.target) throw new Error("压力测试需要选择 Web 或 API 测试环境");
    stress = { concurrency: config.concurrency, requests: config.requests };
  }
  return {
    stress,
    title: field("title", "提测标题", 100),
    project: field("project", "项目名称", 64),
    projectId: typeof raw.projectId === "number" ? raw.projectId : undefined,
    agentId: typeof raw.agentId === "number" ? raw.agentId : undefined,
    version: field("version", "提测版本", 80),
    productId: typeof raw.productId === "number" ? raw.productId : undefined,
    suiteIds: Array.isArray(raw.suiteIds) ? [...new Set(raw.suiteIds.filter(Number.isInteger))] : [],
    environmentIds: Array.isArray(raw.environmentIds) ? raw.environmentIds : [],
    regressionScope: field("regressionScope", "历史影响及关联回归", 6000, true),
    target: url("target", "测试环境地址", !!raw.productId),
    scope: field("scope", "变更及验收要点", 6000),
    owner: field("owner", "提测人", 64),
    submitterId: typeof raw.submitterId === "number" ? raw.submitterId : undefined,
    suite: raw.suite as Fields["suite"],
    kind: raw.kind as Fields["kind"],
    requirements: "",
    prototypeUrl: url("prototypeUrl", "原型地址", true),
    gitRef: field("gitRepo", "Git 仓库地址", 2000, true) ? field("gitRef", "Git 分支或提交号", 200, true) : "",
    gitRepo: gitAddress(field("gitRepo", "Git 仓库地址", 2000, true)),
    apiDocUrl: raw.kind === "ui" ? "" : url("apiDocUrl", "接口文档地址", true),
    apiAuth: raw.kind === "ui" ? undefined : (raw.apiAuth as Auth | undefined),
    attachments: Array.isArray(raw.attachments) ? raw.attachments : [],
  };
}
