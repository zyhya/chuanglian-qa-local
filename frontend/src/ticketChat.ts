import { demoCaseBook, demoReviewBook } from "./demoDossier";
import { storeBlobs } from "./materials";
import { formatId, states, type Ticket } from "./tickets";
import { createUuid } from "./uuid";

export type ChatSource = { section: "details" | "questions" | "cases" | "defects" | "report"; label: string; reportRef?: string };
export type ChatImage = { id: number | string; name: string };
export type ChatTurn = {
  id: number;
  author: string;
  question: string;
  created: number;
  status: "queued" | "running" | "answered" | "failed";
  answer: string;
  error: string;
  sources: ChatSource[];
  images?: ChatImage[];
};
export type ChatHistory = { turns: ChatTurn[]; before: number | null; unavailable: string; executor?: string };

function demoKey(ticketId: number) {
  return `chuanglian.qa.demo.chat.v1.${ticketId}`;
}
export function demoChatHistory(ticketId: number, before?: number): ChatHistory {
  const saved = localStorage.getItem(demoKey(ticketId));
  const turns: ChatTurn[] = saved ? JSON.parse(saved) : [];
  const page = turns.filter(turn => before === undefined || turn.id < before).slice(-31);
  return { turns: page.slice(-30), before: page.length > 30 ? page[1].id : null, unavailable: "" };
}

function demoAnalysis(ticket: Ticket, question: string): Pick<ChatTurn, "answer" | "sources"> {
  const label = `${formatId(ticket.id)}「${ticket.title}」`;
  const details: ChatSource = { section: "details", label: "提测信息" };
  const review = demoReviewBook(ticket).reviews[0];
  if (review && /答疑|需求/.test(question)) {
    const open = review.document.questions.filter(item => item.status !== "answered");
    return { answer: open.length
      ? `${label}还有 ${open.length} 项需求待确认。可先核对 ${open[0].id}「${open[0].title}」。`
      : `${label}当前需求清单已完成答疑。复测时建议按已确认的验收口径核对同一业务记录。`,
    sources: [details, { section: "questions", label: "需求答疑" }] };
  }
  const failed = demoCaseBook(ticket).cases.filter(row => row.outcome?.status === "未通过");
  const counts = ticket.result?.counts;
  if (!counts) {
    return { answer: `${label}当前状态为${states[ticket.executionStatus ?? ticket.status]}。本单还没有可引用的报告计数，建议先查看执行状态和需求答疑，待本批结果生成后再判断通过情况。`, sources: [details] };
  }
  const summary = `${label}记录了通过 ${counts.passed} 条、未通过 ${counts.failed} 条、阻塞 ${counts.blocked} 条。`;
  const next = failed.length
    ? `建议先复核未通过用例 ${failed.slice(0, 3).map(row => row.id).join("、")} 的预期、实际结果和对应证据，再回归同一业务链路。`
    : "建议按报告里的验收点复查关键业务结果；证据不足的用例需补充核对。";
  return { answer: `${summary}\n\n${next}`, sources: [{ section: "report", label: "执行报告" }] };
}

export async function askDemoChat(ticket: Ticket, question: string, files: File[]): Promise<ChatTurn> {
  const key = demoKey(ticket.id);
  const blobs = files.map(file => ({ id: `chat-${createUuid()}`, file }));
  await storeBlobs(blobs);
  try {
    const turns = JSON.parse(localStorage.getItem(key) ?? "[]") as ChatTurn[];
    const reply = demoAnalysis(ticket, question);
    const turn: ChatTurn = {
      id: (turns.at(-1)?.id ?? 0) + 1, author: "示例用户", question, created: Date.now(),
      status: "answered", error: "", sources: reply.sources,
      answer: files.length ? `已收到 ${files.length} 张示例图片。\n\n${reply.answer}` : reply.answer,
      images: blobs.map(({ id, file }) => ({ id, name: file.name })),
    };
    localStorage.setItem(key, JSON.stringify([...turns, turn]));
    return turn;
  } catch (error) {
    await storeBlobs([], blobs.map(({ id }) => id));
    throw error;
  }
}
