import { api } from "./api";
import type { FailureDetail } from "./demo";
import { demoCaseBook } from "./demoDossier";
import { demoAcceptance, issueBook, issueStates, primaryRef, sourceReport, text, token, type DemoAcceptanceReport, type ReportRow } from "./quality";
import { acceptanceStates, fileTypes, formatId, type Acceptance, type FileKind, type Result, type Space, type Status, type Ticket } from "./tickets";

export type BatchReport = Result & { ref: string; label: string; status: Status; finished?: number;
  reportReady?: boolean; executionCounts?: Result["counts"];
  manualPassed?: number; originalCounts?: Result["counts"]; acceptance?: Acceptance; updated?: number; acceptedCases?: number;
  defects?: {缺陷编号: string; 标题: string; 状态: string; 验收结论?: string; 修复版本?: string}[] };

export const overallRef = "overall";

function scopeComplete(counts: Result["counts"]) {
  return !!counts && counts.total > 0 && counts.passed + counts.failed === counts.total && !counts.blocked && !counts.pending;
}

function demoOverall(ticket: Ticket) {
  const projected: DemoAcceptanceReport = {cases: new Map(), issues: [], updated: ticket.updated};
  const acceptance = demoAcceptance(ticket, projected);
  const book = demoCaseBook(ticket);
  const rows: ReportRow[] = book.cases.flatMap(c => {
    const result = projected.cases.get(c.id);
    if (!result) return [];
    return [{code: c.id, definition: c.definition, signature: token(c.definition),
      outcome: {...(c.outcome ?? {}), case_id: c.id, ...result}}];
  });
  const count = (status: string) => rows.filter(row => row.outcome.status === status).length;
  const counts = {total: rows.length, passed: count("已通过"), failed: count("未通过"),
    blocked: count("阻塞"), pending: count("待执行")};
  const status: Status = ["passed", "manual", "retested"].includes(acceptance.state) ? "passed"
    : counts.failed ? "failed" : ticket.executionStatus ?? ticket.status;
  const rawStatuses = rows.map(row => row.outcome.execution_status ?? row.outcome.status);
  const rawCount = (status: string) => rawStatuses.filter(state => state === status).length;
  const executionCounts = {total: rows.length, passed: rawCount("已通过"), failed: rawCount("未通过"), blocked: rawCount("阻塞"), pending: 0};
  const remaining = executionCounts.total - executionCounts.passed - executionCounts.failed;
  executionCounts.pending = remaining - executionCounts.blocked;
  const ready = rows.length > 0 && !remaining && !["queued", "running"].includes(ticket.executionStatus ?? ticket.status);
  const scope = (ticket.resultSuite ?? ticket.suite) === "smoke" ? "冒烟" : "完整回归";
  const report: BatchReport = {ref: overallRef, label: "总体测试报告", status, counts, acceptance,
    note: ready ? `缺陷 ${acceptance.defects} 条，未关闭 ${acceptance.open} 条，已关闭 ${acceptance.defects - acceptance.open} 条。`
      : `${scope}范围内的用例全部执行完成后生成报告。${remaining ? `还有 ${remaining} 条用例需执行。` : ""}`,
    acceptedCases: [...projected.cases.values()].filter(row => row.resolution).length,
    updated: Math.max(projected.updated, ...book.runs.filter(r => r.mode === "execute" && !["queued", "running"].includes(r.status)).map(r => r.updated)),
    defects: projected.issues.map(issue => ({缺陷编号: issue.number, 标题: text(issue.record.title),
      状态: issueStates[issue.state] ?? issue.state, 修复版本: issue.fixVersion,
      验收结论: issue.events[0]?.action === "close" ? "修复复测验收通过" : issue.events[0]?.action === "dismiss" ? "直接关闭" : undefined})),
    files: ready ? ["html", "json"] : [], reportReady: ready, executionCounts};
  return {report, rows};
}

export async function loadOverallReport(space: Space, ticket: Ticket, signal: AbortSignal): Promise<BatchReport> {
  return space === "demo" ? demoOverall(ticket).report : api(reportPath(ticket.id, overallRef) + "summary.json", "GET", undefined, signal);
}

export async function loadBatchReports(space: Space, ticket: Ticket, signal: AbortSignal): Promise<BatchReport[]> {
  if (space === "demo") return demoReports(ticket);
  const reports: BatchReport[] = await api("tickets/" + ticket.id + "/reports", "GET", undefined, signal);
  return reports.filter(report => report.files.includes("html"));
}

async function demoReports(ticket: Ticket): Promise<BatchReport[]> {
  const current = primaryRef(ticket);
  const groups = await issueBook("demo", ticket);
  const runs = demoCaseBook(ticket).runs;
  const records = await Promise.all(groups.reports.map(async ({ ref, label }) => {
    if (ref.startsWith("b")) return;
    const cases = await demoReportRows(ticket, ref);
    const manualPassed = cases.filter(c => c.outcome.manual_pass?.length).length;
    if (ref === current && !manualPassed)
      return ticket.result && scopeComplete(ticket.result.counts)
        ? { ...ticket.result, ref, label, status: ticket.status, finished: ticket.updated } : undefined;
    if (!cases.length || cases.some(c => !["已通过", "未通过"].includes(c.outcome.execution_status ?? c.outcome.status))) return;
    const codes = cases.map(c => c.outcome.status);
    const count = (status: string) => codes.filter(s => s === status).length;
    const run = runs.find(r => ref === "b" + r.id);
    const retest = groups.retests.find(r => r.groups.some(g => ref === "b" + g.run));
    const counts = {
      total: cases.length, passed: count("已通过"), failed: count("未通过"),
      blocked: count("阻塞"), pending: count("待执行"),
    };
    const status: Status = counts.failed ? "failed" : counts.passed === counts.total ? "passed" : "blocked";
    return {
      ref, label, counts, status, finished: ref === current ? ticket.updated : run?.updated ?? retest?.created,
      note: manualPassed ? `通过 ${counts.passed} 条，其中人工通过 ${manualPassed} 条。` : run?.note ?? "示例批次执行结果。",
      files: ["html", "json"] as FileKind[], manualPassed,
    };
  }));
  return records.filter(r => r !== undefined).sort((a, b) => (b.finished ?? 0) - (a.finished ?? 0));
}

export async function demoReportRows(ticket: Ticket, ref: string): Promise<ReportRow[]> {
  if (ref === overallRef) return demoOverall(ticket).rows;
  const rows = (await sourceReport("demo", ticket, ref)).cases;
  const book = demoCaseBook(ticket);
  return rows.map(row => {
    const latest = book.runs.find(run => run.updated >= ticket.updated && run.caseIds.includes(row.code));
    const caseRef = latest ? `b${latest.id}` : primaryRef(ticket);
    const marks = book.cases.find(c => c.id === row.code)?.manualPass;
    if (caseRef !== ref || !marks?.length || row.outcome.status === "已通过") return row;
    return { ...row, outcome: { ...row.outcome, execution_status: row.outcome.status, status: "已通过", manual_pass: marks } };
  });
}

export function reportPath(ticketId: number, ref: string) {
  return "tickets/" + ticketId + "/reports/" + encodeURIComponent(ref) + "/";
}

export function reportFileUrl(ticketId: number, ref: string, kind: FileKind, download = false) {
  return "/api/" + reportPath(ticketId, ref) + fileTypes[kind][0] + (download ? "?download=true" : "");
}

export function reportCounts(report?: BatchReport) {
  const c = report?.reportReady === false ? report.executionCounts ?? report.counts : report?.counts;
  return c ? [
    ["用例总数", c.total], ["通过", c.passed], ["未通过", c.failed],
    ["阻塞 / 待执行", c.blocked + c.pending],
  ] as const : [];
}

export function failureDetails(rows: ReportRow[]): FailureDetail[] {
  return rows.filter(r => r.outcome.status === "未通过").map(({ code, definition, outcome }) => ({
    case_id: code,
    title: text(definition?.["用例标题"]),
    steps: [text(definition?.["前置条件"]), text(definition?.["操作步骤"])].filter(Boolean).join("\n"),
    expected: text(outcome.expected_result || definition?.["预期结果"]),
    actual: text(outcome.actual_result || outcome.reason),
    evidence: text(outcome.evidence),
  }));
}

export function demoReportHtml(ticket: Ticket, report: BatchReport, rows: ReportRow[]) {
  const doc = document.implementation.createHTMLDocument("示例测试报告");
  doc.documentElement.lang = "zh-CN";
  const style = doc.createElement("style");
  style.textContent = "body{font:16px system-ui;max-width:840px;margin:0 auto;padding:28px;line-height:1.65} p{white-space:pre-wrap} h3{margin-top:24px} small{color:#625d73}";
  const charset = doc.createElement("meta");
  charset.setAttribute("charset", "UTF-8");
  doc.head.prepend(charset, style);
  const append = (tag: string, value: string) => {
    const el = doc.createElement(tag);
    el.textContent = value;
    doc.body.append(el);
  };
  append("h1", ticket.title);
  append("small", [formatId(ticket.id), report.label, "示例测试报告"].join(" · "));
  if (report.acceptance) append("p", acceptanceStates[report.acceptance.state]);
  append("p", reportCounts(report).map(([label, value]) => label + " " + value).join("，"));
  append("p", report.note);
  if (report.defects?.length) {
    append("h2", "缺陷验收");
    for (const bug of report.defects)
      append("p", [bug.缺陷编号, bug.标题, bug.状态, bug.验收结论, bug.修复版本].filter(Boolean).join(" · "));
  }
  append("h2", "用例执行结果");
  for (const { code, definition, outcome } of rows) {
    append("h3", [code, text(definition?.["用例标题"]), outcome.status].filter(Boolean).join(" · "));
    if (outcome.resolution) append("p", [outcome.resolution, outcome.sourceRef].filter(Boolean).join(" · "));
    if (outcome.manual_pass?.length)
      append("p", ["人工通过", "原执行结果 " + outcome.execution_status, ...outcome.manual_pass.map(pass => pass.remark)].filter(Boolean).join(" · "));
    append("p", text(outcome.actual_result || outcome.reason));
  }
  for (const f of failureDetails(rows)) {
    append("h3", f.case_id + " 复现步骤");
    append("p", f.steps + "\n预期结果　" + f.expected + "\n实际结果　" + f.actual + "\n证据　" + f.evidence);
  }
  return "<!doctype html>" + doc.documentElement.outerHTML;
}
