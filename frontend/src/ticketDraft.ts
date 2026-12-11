import type { User } from "./access";
import { api } from "./api";
import type { Attachment, Upload } from "./materials";
import type { Space, TicketDraft } from "./tickets";
import { createUuid } from "./uuid";

export type SubmissionStep = 0 | 1 | 2;
type DraftContents = {
  fields: TicketDraft;
  uploads: Upload[];
  step: SubmissionStep;
  attachmentProjectId?: number;
};
export type SavedTicketDraft = DraftContents & { revision: string; savedAt: number };
export type ServerTicketDraft = Omit<DraftContents, "uploads"> & {
  id: string;
  revision: number;
  savedAt: number;
  files: Attachment[];
};
export type DraftSubmission = { id: string; revision: number; fileIds: string[] };
export type DraftRow = {
  id: string;
  revision: number | string;
  status: "draft";
  title: string;
  project: string;
  owner: string;
  version: string;
  kind: TicketDraft["kind"];
  suite: TicketDraft["suite"];
  savedAt: number;
};

export const draftChangeEvent = "qa:ticket-draft-changed";

export function ticketDraftKey(space: Space, user?: User) {
  return JSON.stringify([space, user?.role ?? "guest", user?.username ?? ""]);
}

async function draftStore<T>(
  mode: IDBTransactionMode,
  access: (records: IDBObjectStore, resolve: (value: T) => void) => void,
) {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open("chuanglian.qa.ticket-drafts", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("drafts");
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(new Error("浏览器无法打开草稿存储"));
  });
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = db.transaction("drafts", mode);
      let result: T;
      transaction.oncomplete = () => resolve(result);
      transaction.onabort = () => reject(new Error("草稿读写失败，请检查浏览器存储空间"));
      access(transaction.objectStore("drafts"), value => { result = value; });
    });
  } finally {
    db.close();
  }
}

export function readTicketDraft(key: string) {
  return draftStore<SavedTicketDraft | undefined>("readonly", (records, resolve) => {
    const request = records.get(key);
    request.onsuccess = () => resolve(request.result);
  });
}

export async function saveTicketDraft(key: string, expected: string | undefined, contents: DraftContents) {
  const draft = { ...contents, revision: createUuid(), savedAt: Date.now() };
  const saved = await draftStore<boolean>("readwrite", (records, resolve) => {
    const request = records.get(key);
    request.onsuccess = () => {
      if (request.result?.revision !== expected) {
        resolve(false);
        return;
      }
      records.put(draft, key);
      resolve(true);
    };
  });
  if (saved) window.dispatchEvent(new Event(draftChangeEvent));
  return saved ? draft : undefined;
}

export async function clearTicketDraft(key: string, revision: string) {
  const removed = await draftStore<boolean>("readwrite", (records, resolve) => {
    const request = records.get(key);
    request.onsuccess = () => {
      const matches = request.result?.revision === revision;
      if (matches) records.delete(key);
      resolve(matches);
    };
  });
  if (removed) window.dispatchEvent(new Event(draftChangeEvent));
  return removed;
}

export function draftRow(draft: SavedTicketDraft): DraftRow {
  const { title, project, owner, version, kind, suite } = draft.fields;
  return {
    id: "local", revision: draft.revision, status: "draft",
    title, project, owner, version, kind, suite, savedAt: draft.savedAt,
  };
}

export function readServerDraft(id: string): Promise<ServerTicketDraft> {
  return api("ticket-drafts/" + id);
}

export function serverDraftAttachment(draftId: string, fileId: string) {
  return "/api/ticket-drafts/" + draftId + "/attachments/" + fileId;
}

export function deleteServerDraft(draft: DraftRow) {
  return api("ticket-drafts/" + draft.id + "?revision=" + draft.revision, "DELETE");
}

export async function saveServerDraft(
  id: string,
  revision: number | undefined,
  draft: DraftContents,
  fileIds: string[] = [],
): Promise<ServerTicketDraft> {
  const { target, requirements, ...fields } = draft.fields;
  const submission = {
    revision,
    fields: { ...fields, owner: fields.owner ?? "", project: fields.project ?? "" },
    step: draft.step,
    attachmentProjectId: draft.attachmentProjectId,
    fileIds,
  };
  if (!draft.uploads.length) return api("ticket-drafts/" + id, "PUT", submission);
  const form = new FormData();
  form.append("submission", JSON.stringify(submission));
  for (const { role, file } of draft.uploads) form.append(role, file, file.name);
  return api("ticket-drafts/" + id, "PUT", form);
}

const migrations = new Map<string, Promise<ServerTicketDraft | undefined>>();

export function migrateTicketDraft(key: string) {
  const pending = migrations.get(key);
  if (pending) return pending;
  const migration = (async () => {
    // Older versions store one draft in IndexedDB. Its revision is a UUID and
    // serves as a stable server draft ID if another tab already migrated it.
    const local = await readTicketDraft(key);
    if (!local) return;
    let remote: ServerTicketDraft;
    try {
      remote = await saveServerDraft(local.revision, undefined, local);
    } catch (error) {
      remote = await readServerDraft(local.revision).catch(() => { throw error; });
    }
    await clearTicketDraft(key, local.revision);
    return remote;
  })().finally(() => migrations.delete(key));
  migrations.set(key, migration);
  return migration;
}
