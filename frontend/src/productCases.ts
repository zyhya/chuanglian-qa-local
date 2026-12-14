import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { api } from "./api";
import { demoCaseBook } from "./demoDossier";
import {
  changed,
  demoReview,
  saveBook,
  seedLibrary,
  token,
  type Definition,
  type Library,
  type Revision,
  type Suite,
} from "./quality";
import type { Catalog } from "./catalog";
import type { Space, Ticket } from "./tickets";

export type CaseEntry = {
  current: Revision;
  releasedVersion?: string;
  history: Pick<Revision, "id" | "version" | "source">[];
};
export const demoCaseScriptKey = (product: number, revision: number) =>
  `chuanglian.qa.demo.products/${product}/case-scripts/${revision}`;
export type CatalogPage = {
  items: CaseEntry[];
  total: number;
  page: number;
  count: number;
  modules: string[];
  terminals: string[];
  tags: string[];
  suites: Suite[];
};
export type Filters = {
  search: string;
  module: string;
  terminal: string;
  tag: string;
};
type Counts = {
  added: number;
  updated: number;
  unchanged: number;
  total: number;
  token: string;
};
type Action = "added" | "updated" | "unchanged";
export type ImportPreview = Counts & {
  rows?: { location: string; code: string; title: string; action: Action }[];
};
export type Release = Counts & {
  version: string;
  tickets: number;
  pending: number;
  published?: number;
};
type SourceRow = {
  definition: Definition;
  location: string;
  source: Revision["source"];
  terminals?: string[];
  approved: boolean;
  pin?: number;
  inherited?: boolean;
};
const identity = (d: Definition) =>
  JSON.stringify([String(d["测试模块"] ?? "").trim(), d["用例编号"]]);
const hash = (v: unknown) =>
  bytesToHex(sha256(new TextEncoder().encode(JSON.stringify(v))));
const labels = (v: unknown) => [
  ...new Set(
    (Array.isArray(v) ? v : String(v ?? "").split(/[,，、;；]/))
      .map((x) => String(x).trim())
      .filter(Boolean),
  ),
];

function currentCases(b: Library) {
  const result = new Map<number, Revision>();
  for (const r of b.cases) {
    const head = b.heads?.[r.item];
    if (
      head
        ? head.revision === r.id
        : r.version > (result.get(r.item)?.version ?? 0)
    )
      result.set(r.item, r);
  }
  return [...result.values()];
}

export async function catalogPage(
  space: Space,
  c: Catalog,
  pid: number,
  page: number,
  size: number,
  f: Filters,
): Promise<CatalogPage> {
  if (space === "team")
    return api(
      `products/${pid}/case-catalog?` +
        new URLSearchParams({ ...f, page: String(page), size: String(size) }),
    );
  const b = seedLibrary(c, pid),
    cases = currentCases(b);
  const rows = cases.filter(
    (r) =>
      (!f.module || r.definition["测试模块"] === f.module) &&
      (!f.tag || r.tags.includes(f.tag)) &&
      (!f.terminal || r.terminals.includes(f.terminal)) &&
      ["用例编号", "用例标题", "测试模块"].some((k) =>
        String(r.definition[k] ?? "")
          .toLowerCase()
          .includes(f.search.toLowerCase()),
      ),
  );
  page = Math.min(page, Math.max(1, Math.ceil(rows.length / size)));
  return {
    items: rows.slice((page - 1) * size, page * size).map((current) => ({
      current: { ...current, scriptBound: localStorage.getItem(demoCaseScriptKey(pid, current.id)) !== null },
      releasedVersion: b.heads?.[current.item]?.release,
      history: b.cases
        .filter((r) => r.item === current.item && r.id !== current.id)
        .sort((a, b) => b.version - a.version),
    })),
    total: rows.length,
    page,
    count: cases.length,
    suites: b.suites,
    modules: [
      ...new Set(
        cases
          .map((r) => String(r.definition["测试模块"] ?? ""))
          .filter(Boolean),
      ),
    ].sort(),
    tags: [...new Set(cases.flatMap((r) => r.tags))].sort(),
    terminals: [...new Set(cases.flatMap((r) => r.terminals))].sort(),
  };
}

export async function suiteOptions(
  space: Space,
  c: Catalog,
  pid: number,
): Promise<Suite[]> {
  if (space === "team") return api(`products/${pid}/suites`);
  const b = seedLibrary(c, pid),
    keys = new Map<string, number>(),
    members = new Map<number, number>();
  for (const r of b.cases) {
    const k = token(r.definition);
    if (!keys.has(k)) keys.set(k, r.id);
    members.set(r.id, keys.get(k)!);
  }
  return b.suites.map((s) => ({
    ...s,
    memberKeys: s.members.map((id) => members.get(id) ?? id),
  }));
}

function demoPlan(b: Library, rows: SourceRow[], version?: string) {
  const cases = currentCases(b),
    byCode = new Map<string, Revision>();
  for (const r of b.cases)
    byCode.set(
      identity(r.definition),
      cases.find((x) => x.item === r.item)!,
    );
  const release = version ? b.releases?.[version] : undefined;
  const counts = { added: 0, updated: 0, unchanged: 0 };
  const entries = rows.map((row) => {
    const d = row.definition,
      sig = token(d);
    const pinned = row.pin ? b.cases.find((r) => r.id === row.pin) : undefined;
    const old =
      (pinned
        ? cases.find((r) => r.item === pinned.item)
        : byCode.get(identity(d))) ??
      (version ? cases.find((r) => token(r.definition) === sig) : undefined);
    const synced = !!(old && release?.signatures[old.item] === sig);
    const newer = old && b.heads?.[old.item]?.release;
    const superseded = !!(
      release &&
      newer &&
      (b.releases?.[newer]?.published ?? 0) > release.published
    );
    const action: Action = !old
      ? "added"
      : synced || superseded || row.inherited || token(old.definition) === sig
        ? "unchanged"
        : "updated";
    counts[action]++;
    return { row, old, sig, synced, superseded, action };
  });
  const digest = hash([
    version,
    entries.map((e) => [
      e.row.source,
      e.sig,
      e.old?.id,
      e.synced,
      e.superseded,
      e.row.approved,
    ]),
  ]);
  return {
    entries,
    summary: { ...counts, token: digest, total: entries.length },
  };
}

function applyDemo(
  b: Library,
  entries: ReturnType<typeof demoPlan>["entries"],
  version?: string,
) {
  b.heads ??= {};
  const heads = new Map<number, number>();
  const release = version
    ? ((b.releases ??= {})[version] ??= {
        published: Date.now(),
        signatures: {},
      })
    : undefined;
  let id = Math.max(0, ...b.cases.map((r) => r.id));
  for (const { row, old, synced, superseded, sig, action } of entries) {
    if (synced || (!version && action === "unchanged")) continue;
    let member =
      old &&
      b.cases.find((r) => r.item === old.item && token(r.definition) === sig);
    if (!member) {
      const d = { ...row.definition };
      if (row.pin && old) d["用例编号"] = old.definition["用例编号"];
      const rid = ++id;
      member = {
        id: rid,
        item: old?.item ?? rid,
        version:
          1 +
          Math.max(
            0,
            ...b.cases
              .filter((r) => r.item === old?.item)
              .map((r) => r.version),
          ),
        definition: d,
        approved: row.approved,
        source: row.source,
        terminals:
          row.terminals ??
          (d["适用终端"] ? labels(d["适用终端"]) : (old?.terminals ?? [])),
        tags: d["标签"] ? labels(d["标签"]) : (old?.tags ?? []),
      };
      b.cases.unshift(member);
    } else if (row.approved) {
      member.approved = true;
    }
    if (release) release.signatures[member.item] = sig;
    if (superseded) continue;
    const rid = row.inherited && old ? old.id : member.id;
    b.heads[member.item] = { revision: rid, release: version };
    heads.set(member.item, rid);
  }
  const byId = new Map(b.cases.map((r) => [r.id, r.item]));
  for (const s of b.suites) {
    const members = s.members.map((id) => heads.get(byId.get(id)!) ?? id);
    if (members.some((id, i) => id !== s.members[i])) {
      s.members = members;
      s.version++;
    }
  }
}

export async function importCases(
  space: Space,
  c: Catalog,
  pid: number,
  file: File,
  expected?: string,
): Promise<ImportPreview> {
  const data = new FormData();
  data.set("file", file);
  if (expected) data.set("token", expected);
  if (space === "team") {
    const r = await api(
      `products/${pid}/case-import/${expected ? "confirm" : "preview"}`,
      "POST",
      data,
    );
    if (expected) changed.value++;
    return r;
  }
  const parsed: { rows: { location: string; definition: Definition }[] } =
    await api("case-library/parse", "POST", data);
  const b = seedLibrary(c, pid);
  const rows = parsed.rows.map((r) => ({
    ...r,
    approved: false,
    source: {
      ticket: null,
      ref: "file",
      file: file.name,
      code: r.definition["用例编号"],
    },
  }));
  const plan = demoPlan(b, rows);
  if (expected) {
    if (expected !== plan.summary.token)
      throw Error("产品用例已变化，请重新预览文件");
    applyDemo(b, plan.entries);
    saveBook(pid, b);
  }
  return {
    ...plan.summary,
    rows: plan.entries.slice(0, 100).map((e) => ({
      location: e.row.location,
      code: e.row.source.code,
      title: e.row.definition["用例标题"],
      action: e.action,
    })),
  };
}

export async function releaseVersion(
  space: Space,
  c: Catalog,
  pid: number,
  version: string,
  vid: number | undefined,
  tickets: Ticket[],
  expected?: string,
): Promise<Release> {
  if (space === "team") {
    const r = await api(
      `products/${pid}/versions/${vid}/release`,
      expected ? "POST" : "GET",
      expected ? { token: expected } : undefined,
    );
    if (expected) changed.value++;
    return r;
  }
  const b = seedLibrary(c, pid),
    selected = tickets
      .filter((t) => t.productId === pid && t.version === version)
      .sort((a, b) => a.created - b.created || a.id - b.id);
  const rows = new Map<string, SourceRow>();
  for (const t of selected) {
    const approvals = new Set(
      demoReview(t)
        .cases.filter((r) => r.decision === "approved")
        .map((r) => r.token),
    );
    for (const { id: code, definition } of demoCaseBook(t).cases) {
      const pin = t.suiteInputs?.find((i) => "LIB-" + i.revision === code);
      const orig = pin && b.cases.find((r) => r.id === pin.revision);
      const key = identity(orig?.definition ?? definition),
        inherited = !!(orig && token(orig.definition) === token(definition));
      if (inherited && rows.has(key) && !rows.get(key)?.inherited) continue;
      rows.set(key, {
        location: code,
        definition,
        source: { ticket: t.id, ref: "release", code },
        approved: approvals.has(token(definition)),
        terminals: labels(
          t.testEnvironments?.map((e) => e.terminal ?? "web") ?? [],
        ),
        pin: pin?.revision,
        inherited,
      });
    }
  }
  const plan = demoPlan(b, [...rows.values()], version);
  if (expected) {
    if (expected !== plan.summary.token)
      throw Error("用例已变化，请重新预览上线清单");
    applyDemo(b, plan.entries, version);
    saveBook(pid, b);
  }
  return {
    ...plan.summary,
    version,
    tickets: selected.length,
    pending: plan.entries.filter((e) => !e.synced).length,
    published: b.releases?.[version]?.published,
  };
}

export function renameRelease(
  c: Catalog,
  pid: number,
  old: string,
  name: string,
) {
  const b = seedLibrary(c, pid),
    r = b.releases?.[old];
  if (!r) return;
  b.releases![name] = r;
  delete b.releases![old];
  for (const head of Object.values(b.heads ?? {}))
    if (head.release === old) head.release = name;
  saveBook(pid, b);
}
