import type { Definition } from "./quality";

const values = new Set(["高", "中", "低"]);
const ranks: Record<string, number> = { 高: 0, 中: 1, 低: 2, 未标注: 3 };
export type PriorityOrder = "default" | "high" | "low";

export function priorityLabel(definition?: Definition) {
  const value = String(definition?.优先级 ?? "").trim();
  return values.has(value) ? value : "未标注";
}

export function priorityClass(definition?: Definition) {
  const value = priorityLabel(definition);
  return value === "高" ? "priority-high" : value === "中" ? "priority-medium" : value === "低" ? "priority-low" : "priority-none";
}

export function priorityRank(definition?: Definition) {
  return ranks[priorityLabel(definition)] ?? 3;
}

export function sortByPriority<T>(rows: T[], order: PriorityOrder, definition: (row: T) => Definition | undefined) {
  if (order === "default") return rows;
  const direction = order === "high" ? 1 : -1;
  return rows
    .map((row, index) => ({ row, index, rank: priorityRank(definition(row)) }))
    .sort((left, right) => (left.rank - right.rank) * direction || left.index - right.index)
    .map((item) => item.row);
}

export function smokeRemark(remark: unknown, enabled: boolean) {
  const text = Array.isArray(remark) ? remark.map(String).join("\n") : String(remark ?? "");
  const marker = "【冒烟】";
  if (enabled) return text.startsWith(marker) ? text : marker + text;
  return text.startsWith(marker) ? text.slice(marker.length) : text;
}

export function isSmoke(definition?: Definition) {
  const raw = definition?.["备注"];
  const text = Array.isArray(raw) ? raw.map(String).join("\n") : String(raw ?? "");
  return text.startsWith("【冒烟】");
}

export function caseSearchText(code: string, definition?: Definition) {
  const flatten = (value: unknown): string => {
    if (value == null) return "";
    if (Array.isArray(value)) return value.map(flatten).filter(Boolean).join(" ");
    if (typeof value === "object") return Object.values(value).map(flatten).filter(Boolean).join(" ");
    return String(value);
  };
  return [code, definition?.["用例标题"], definition?.["操作步骤"], definition?.["预期结果"]]
    .map(flatten)
    .join(" ")
    .replace(/\s+/g, " ")
    .toLowerCase();
}
