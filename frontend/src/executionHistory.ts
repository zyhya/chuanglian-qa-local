import type { Result, RunEvent, Status, Ticket } from "./tickets";

export type BatchHistory = { id: number; number?: number; mode: "design" | "execute"; created: number; updated: number; status: Status };
export type AttemptHistory = { number: number; status: Status; result?: Result | null };
type LogGroup = { key: string; title: string; at: number; events: RunEvent[]; status?: Status; systemId?: number };

export function groupExecutionHistory(ticket: Ticket, batches: BatchHistory[], attempts: AttemptHistory[]) {
  const groups = new Map<string, LogGroup>();
  function group(key: string, title: string, at: number) {
    let row = groups.get(key);
    if (!row) {
      row = { key, title, at, events: [] };
      groups.set(key, row);
    }
    return row;
  }

  const archived = new Map(attempts.map(a => [a.number, a]));
  const batchNumbers = new Map([...batches].sort((a, b) => a.id - b.id).map((batch, index) => [batch.id, batch.number ?? index + 1]));
  const batchBoundaries = new Map<number, Set<number>>();
  for (const batch of batches) {
    const label = batch.mode === "design" ? "生成用例" : "执行用例";
    const row = group("batch-" + batch.id, `第 ${batchNumbers.get(batch.id)} 批 · ${label}`, batch.created);
    row.status = batch.status;
    row.systemId = batch.id;
    for (const at of [batch.created, batch.updated]) {
      const ids = batchBoundaries.get(at) ?? new Set<number>();
      ids.add(batch.id);
      batchBoundaries.set(at, ids);
    }
  }

  let attempt = 1;
  let primaryFinished = false;
  let seenDemoStart = false;
  for (const event of ticket.events) {
    const shown = event.text
      .replace(/^(用例设计|选定用例(?:执行)?|生成用例)\s*#(\d+)\s*·/, (_, label, id) => {
        const number = batchNumbers.get(Number(id));
        return `${label} · ${number ? `第 ${number} 批` : `历史记录 #${id}`}`;
      })
      .replace(/接续评审批次 #(\d+)/g, (_, id) => {
        const number = batchNumbers.get(Number(id));
        return number ? `接续第 ${number} 批` : `接续历史批次 #${id}`;
      });
    const shownEvent = shown === event.text ? event : { ...event, text: shown };
    const retry = /^第\s*(\d+)\s*次提测(?:已重新排队|继续执行(?: · (?:接续评审批次 #\d+|接续第 \d+ 批))?)$/.exec(event.text);
    if (retry) {
      attempt = Number(retry[1]);
      primaryFinished = false;
    } else if (event.text === "已继续本轮提测") {
      primaryFinished = false;
    } else if (event.text === "示例提测单已进入队列") {
      if (seenDemoStart) attempt++;
      seenDemoStart = true;
      primaryFinished = false;
    }

    // Older batch completions only carry their batch number in the message.
    const tagged = /^(?:用例设计|选定用例(?:执行)?|生成用例)\s*#(\d+)\s*·|^第\s*(\d+)\s*批/.exec(event.text);
    let batchId = event.workflow?.batch ?? Number(tagged?.[1] || tagged?.[2] || 0);
    const outsideRun = /^(需求答疑清单已更新|已上传产品回复)/.test(event.text);
    if (!batchId && !event.workflow && primaryFinished && !outsideRun) {
      // Some imported batch records share an exact timestamp with their unlabelled log.
      const ids = batchBoundaries.get(event.at);
      if (ids?.size === 1) batchId = [...ids][0];
    }
    if (batchId > 0) {
      const number = batchNumbers.get(batchId);
      const row = group("batch-" + batchId, number ? `第 ${number} 批` : `历史批次 #${batchId}`, event.at);
      row.systemId = batchId;
      row.events.push(shownEvent);
    } else if (outsideRun || (primaryFinished && !event.workflow)) {
      group("notes", "提测单补充记录", event.at).events.push(shownEvent);
    } else {
      const row = group("attempt-" + attempt, `第 ${attempt} 次提测`, event.at);
      row.events.push(shownEvent);
      const archive = archived.get(attempt);
      row.status = archive?.status;
      const result = archive ? archive.result : ticket.result;
      if (result?.note && event.text === result.note) primaryFinished = true;
    }
  }
  const currentAttemptKey = "attempt-" + attempt;
  const current = groups.get(currentAttemptKey);
  if (current) current.status = ticket.status;
  const rows = [...groups.values()].filter(g => g.key !== "notes").sort((a, b) => b.at - a.at);
  const notes = groups.get("notes");
  if (notes) rows.push(notes);
  return { rows, currentAttemptKey };
}
