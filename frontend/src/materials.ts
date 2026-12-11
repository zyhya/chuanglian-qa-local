export type Role = "requirement" | "api";
export type Attachment = { id: string; name: string; size: number; role: Role };
export type Upload = { role: Role; file: File };
export const authNames = {
  none: "无需鉴权",
  bearer: "Bearer Token",
  cookie: "Cookie",
  header: "自定义请求头",
  basic: "Basic 账号密码",
} as const;
export type Auth = {
  type: keyof typeof authNames;
  header?: string;
  username?: string;
  secret?: string;
};
export type Database = {
  id: number;
  name: string;
  engine: "mysql" | "mongo";
  host: string;
  port: number;
  database: string;
  username: string;
  authSource: string;
  tls: boolean;
  enabled: boolean;
  hasPassword: boolean;
};
export type DatabaseInput = Omit<Database, "id" | "hasPassword"> & {
  password?: string;
};
export type DatabaseSummary = Pick<
  Database,
  "id" | "name" | "engine" | "database"
>;
export const engineNames = { mysql: "MySQL", mongo: "MongoDB" };
export function fileSize(n: number) {
  return n < 1024
    ? n + " B"
    : n < 1048576
      ? Math.ceil(n / 1024) + " KB"
      : (n / 1048576).toFixed(1) + " MB";
}
export function validateFiles(old: Attachment[], uploads: Upload[]) {
  if (old.length + uploads.length > 8)
    throw new Error("每张提测单最多上传 8 个附件");
  if (uploads.some((u) => !u.file.size || u.file.size > 10 * 1024 * 1024))
    throw new Error("每个附件最多 10 MB，且不能为空");
  if (
    [...old.map((a) => a.size), ...uploads.map((u) => u.file.size)].reduce(
      (sum, n) => sum + n,
      0,
    ) >
    25 * 1024 * 1024
  )
    throw new Error("本单附件合计最多 25 MB");
}
export function gitAddress(value: string) {
  if (!value) return "";
  if (!/\s/.test(value)) {
    if (/^git@[a-z0-9.-]+:[a-z0-9_./~-]+$/i.test(value)) return value;
    try {
      const u = new URL(value);
      if (
        ["https:", "http:", "ssh:"].includes(u.protocol) &&
        u.hostname &&
        u.pathname.replace(/^\/+/, "") &&
        !u.password &&
        !u.search &&
        !u.hash &&
        (!u.username || (u.protocol === "ssh:" && u.username === "git"))
      )
        return value;
    } catch {}
  }
  throw new Error("请填写不含凭据的 HTTP(S) 或 SSH Git 仓库地址");
}
async function blobStore(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("chuanglian.qa.demo.materials", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("files");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(new Error("浏览器无法打开示例附件存储"));
  });
}
export async function storeBlobs(
  added: { id: string; file: File }[],
  removed: string[] = [],
) {
  if (!added.length && !removed.length) return;
  const db = await blobStore();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction("files", "readwrite");
      const files = tx.objectStore("files");
      added.forEach((a) => files.put(a.file, a.id));
      removed.forEach((id) => files.delete(id));
      tx.oncomplete = () => resolve();
      tx.onabort = () =>
        reject(new Error("浏览器保存附件失败，请检查可用空间"));
    });
  } finally {
    db.close();
  }
}
export async function demoFile(id: string) {
  const db = await blobStore();
  try {
    const file = await new Promise<Blob | undefined>((resolve, reject) => {
      const r = db.transaction("files").objectStore("files").get(id);
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(new Error("读取附件失败"));
    });
    if (!file) throw new Error("此浏览器中没有该附件");
    return file;
  } finally {
    db.close();
  }
}
export async function downloadDemo(a: Pick<Attachment, "id" | "name">) {
  const url = URL.createObjectURL(await demoFile(a.id));
  const link = document.createElement("a");
  link.href = url;
  link.download = a.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
