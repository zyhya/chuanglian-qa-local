import type { DataPreparationRow, Result, Status } from "./tickets";
import { explainBlockReason, type BlockExplanation } from "./blockReasons";
import type { FunctionTree } from "./quality";

export type RecordFields = Record<string, unknown>;
export const dataPlanModes = { create: "创建专用数据", select: "按条件查询", select_or_create: "查找，缺少时创建", absent: "核查不存在" } as const;
export type DataRequirement = {
  key: string; mode: keyof typeof dataPlanModes; condition: string; prepare: string;
  locate: string; check_fields: string[]; cleanup: string; terminals?: string[]; fallback_create?: string;
  dataset?: string; expected_count?: number; share_read_only?: boolean; max_create?: number;
  api_capability?: string; api_params?: Record<string, string | number | boolean | null>;
};
export type DataBinding = {
  key: string; environment_id: number; record_id: string; business_key: string;
  observed: Record<string, unknown>; cleanup_result?: string;
};
export type Outcome = {
  case_id: string;
  status: string;
  actual_result?: string;
  expected_result?: string;
  reason?: string;
  evidence?: unknown;
  execution_source?: "approved-script";
  data_bindings?: DataBinding[];
  execution_status?: string;
  sourceRef?: string;
  resolution?: string;
  manual_pass?: { issue?: string; actor?: string; at?: number; remark: string }[];
  manualAcceptance?: { runId: string; recordedAt: number; reason: string };
  manual?: boolean;
  issue?: string;
};
export type Case = {
  id: string;
  definition: RecordFields;
  smoke: boolean;
  manual: boolean;
  outcome?: Outcome;
  preparation?: Pick<DataPreparationRow, "state" | "reason">;
  manualVersion?: string;
  manualPass?: { issue?: string; actor?: string; at: number; remark: string }[];
};

export function caseResult(c: Case) {
  if (c.manualPass?.length) return "已通过";
  const status = c.outcome?.status;
  if (!status || status === "待执行" || status === "阻塞" || status === "已阻塞") {
    if (c.preparation?.state === "ready") return "待执行";
    if (c.preparation?.state === "blocked") return "阻塞";
  }
  return status ?? "待执行";
}

export function caseOutcomeDetails(outcome: Outcome, preconditions = ""): {
  actual: string; reason: string; block?: BlockExplanation;
} {
  const actual = typeof outcome.actual_result === "string" ? outcome.actual_result.trim() : "";
  const reason = typeof outcome.reason === "string" ? outcome.reason.trim() : "";
  if (outcome.status === "阻塞" || outcome.status === "已阻塞") {
    const recorded = [reason, actual].find(text => text && !/^(已?阻塞|待执行|未执行)[。.]?$/.test(text));
    return { actual: actual === recorded ? "" : actual, reason: "", block: explainBlockReason(recorded ?? "", preconditions) };
  }
  return { actual: actual || reason, reason: actual && actual !== reason ? reason : "" };
}

export type ManualCaseTarget = { code: string; version: string };

export function canManuallyPass(c: Case) {
  return Boolean(c.manualVersion) && ["未通过", "阻塞", "待执行"].includes(caseResult(c));
}

export function manualPassNote(c: Case) {
  if (!c.manualPass?.length) return "";
  const issues = c.manualPass.flatMap(decision => decision.issue ? [decision.issue] : []);
  const notes = issues.length ? [`手动通过（直接关闭 ${issues.join("、")}）`] : [];
  for (const decision of c.manualPass)
    if (!decision.issue) notes.push(decision.remark ? `人工通过 · ${decision.remark}` : "人工通过");
  return notes.join("\n");
}
export type Run = {
  id: number;
  number?: number;
  scopeLabel?: string;
  mode: "design" | "execute";
  preparationOnly?: boolean;
  caseIds: string[];
  created: number;
  updated: number;
  status: Status;
  note: string;
  outcomes: Outcome[];
};
export type Activity = { executionBlock: string; revision: string; runs: Run[]; primary: Outcome[] };
export type CaseBook = {
  activity?: Activity;
  cases: Case[];
  functionTree?: FunctionTree;
  defects: { batch: number; number?: number; record: RecordFields }[];
  runs: Run[];
  assets: { batch: number; number?: number; kind: string }[];
  attempts: {
    number: number;
    status: Status;
    finished: number;
    result?: Result;
  }[];
};

export type Question={id:string;title:string;source:string;description:string;impact:string;ask:string;status:'pending'|'answered'|'clarify';decision?:string;answer_ref?:string;evidence_indexes?:number[]};
export type Review={id:number;created:number;hasWord:boolean;document:{summary?:string;questions:Question[]}};
export type TextReply = {
  id: string; versionId: number; questionId: string; author: string; text: string;
  created: number; processed: boolean; submitted: boolean; revision: number;
};
export type ReviewBook={reviews:Review[];textReplies?:TextReply[];replies:{id:string;name:string;size:number;created:number;processed:boolean}[];active:boolean};
