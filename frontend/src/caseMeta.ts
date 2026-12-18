import type { Definition } from "./quality";

const values = new Set(["高", "中", "低"]);

export function priorityLabel(definition?: Definition) {
  const value = String(definition?.优先级 ?? "").trim();
  return values.has(value) ? value : "未标注";
}

export function priorityClass(definition?: Definition) {
  const value = priorityLabel(definition);
  return value === "高" ? "priority-high" : value === "中" ? "priority-medium" : value === "低" ? "priority-low" : "priority-none";
}
