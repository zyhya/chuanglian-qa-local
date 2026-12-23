export type IntakeSeverity = "待评估" | "致命" | "严重" | "一般" | "轻微";

export type IntakeDraft = {
  title: string;
  module: string;
  severity: IntakeSeverity;
  severityReason: string;
  preconditions: string;
  steps: string;
  expected: string;
  actual: string;
  data: string;
  evidenceNote: string;
  sourceText: string;
};

export type IntakeResult = {
  rulesVersion?: number;
  issues: IntakeDraft[];
  ignored: { text: string; reason: string }[];
};

export type IntakeView = {
  id: number;
  ticketId: number;
  state: "analyzing" | "ready" | "failed" | "confirmed";
  reporter: string;
  text: string;
  result: IntakeResult;
  error: string;
  profile: { engine?: string; model?: string; effort?: string; provider?: string };
  created: number;
  finished?: number;
  confirmedBy?: string;
  confirmed?: number;
  confirmedItems?: IntakeDraft[];
  issues?: { id: number; number: string }[];
};

export type ConfirmedIssue = { id: number; number: string };

export function intakeComplete(item: IntakeDraft) {
  return Boolean(
    item.title.trim() && item.steps.trim() && item.expected.trim() && item.actual.trim() &&
    (item.severity === "待评估" || item.severityReason.trim()),
  );
}

export function intakeWarning(item: IntakeDraft) {
  const missing = [
    !item.title.trim() ? "缺陷标题" : "",
    !item.steps.trim() ? "复现步骤" : "",
    !item.expected.trim() ? "预期结果" : "",
    !item.actual.trim() ? "实际结果" : "",
    item.severity !== "待评估" && !item.severityReason.trim() ? "严重程度判定依据" : "",
  ].filter(Boolean);
  return missing.length ? "请补充：" + missing.join("、") : "";
}

export function blankIntakeDraft(source = ""): IntakeDraft {
  return {
    title: "", module: "未归类", severity: "待评估", severityReason: "",
    preconditions: "", steps: source, expected: "", actual: "", data: "",
    evidenceNote: "", sourceText: source,
  };
}

/** Local demonstration parser for the example workspace. Real workspaces use the model. */
export function demoIssueIntake(text: string): IntakeResult {
  const issues: IntakeDraft[] = [];
  const ignored: IntakeResult["ignored"] = [];
  for (const raw of text.split(/\r?\n/)) {
    const source = raw.trim();
    if (!source) continue;
    const clean = source.replace(/^\s*(?:\d+[、.．)）]|[-*+•])\s*/, "").trim();
    if (!clean) continue;
    if (/^[#【\[].*[#】\]]$/.test(clean) || /^bug\s*记录[:：]?$/i.test(clean)) {
      ignored.push({ text: source, reason: "标题或说明，不是独立缺陷" });
      continue;
    }
    const explicit = clean.match(/(?:应该|应当|需要|需|必须)([^，。；;\n]+)/);
    const actualMatch = clean.match(/现在(?:完全)?([^，。；;\n]+)/);
    const beforeDash = clean.split(/[-—：:]/, 1)[0].trim();
    issues.push({
      title: clean.slice(0, 100),
      module: beforeDash && beforeDash.length <= 20 ? beforeDash : "未归类",
      severity: "待评估", severityReason: "",
      preconditions: "使用该功能所属角色的示例账号进入对应页面。",
      steps: clean,
      expected: explicit ? "应" + explicit[1].trim().replace(/^该/, "") : "按需求规则正确处理并展示可核对结果。",
      actual: actualMatch ? "现在" + actualMatch[1].trim() : clean,
      data: "沿用示例线索及关联产品数据。",
      evidenceNote: "来源：用户粘贴的缺陷文案（示例工作区本地规则识别）。",
      sourceText: source,
    });
  }
  return { issues, ignored };
}
