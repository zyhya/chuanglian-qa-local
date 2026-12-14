import { unzipSync, zipSync } from "fflate";
import { parse } from "yaml";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";

const maxManifest = 512 * 1024;
function readManifest(bytes: Uint8Array) {
  if (bytes.length > maxManifest) throw new Error("SKILL.md 超过 512 KB");
  const source = new TextDecoder("utf-8", { fatal: true }).decode(bytes).replace(/\r\n/g, "\n");
  const header = /^---[ \t]*\n([\s\S]+?)\n---[ \t]*(?:\n|$)/.exec(source);
  if (!header || header[1].length > 16384 || !source.slice(header[0].length).trim()) throw new Error("SKILL.md 需要 YAML 信息和正文");
  const meta = parse(header[1], {maxAliasCount: 0});
  if (typeof meta?.name !== "string" || !/^[\p{L}\p{N}_-](?:[\p{L}\p{N} ._-]{0,78}[\p{L}\p{N}_-])?$/u.test(meta.name))
    throw new Error("请在 SKILL.md 中填写有效的 name");
  if (typeof meta.description !== "string" || !meta.description.trim()) throw new Error("请在 SKILL.md 中填写 description");
  const version = meta.version ?? meta.metadata?.version ?? "";
  if (![undefined, "managed", "hybrid", "skill"].includes(meta.run_mode)) throw new Error("run_mode 无效");
  for (const field of [meta.capabilities, meta.browser, meta.output, meta.stage_skills]) {
    if (field !== undefined && (!field || typeof field !== "object" || Array.isArray(field))) throw new Error("Skill 声明需为 YAML 映射");
  }
  if (Object.values(meta.capabilities ?? {}).some(value => typeof value !== "boolean")) throw new Error("能力声明须为布尔值");
  if (meta.capabilities?.partial_repair && !meta.capabilities.session_reuse) throw new Error("partial_repair 需要 session_reuse");
  if (meta.browser?.headless !== undefined && meta.browser.headless !== true) throw new Error("平台 Playwright 使用无头模式");
  const formats = {testcase: ["json", "xlsx"], execution: ["json", "junit", "playwright"], report: ["html"]};
  for (const [field, allowed] of Object.entries(formats)) {
    if (meta.output?.[field] !== undefined && !allowed.includes(meta.output[field])) throw new Error(`output.${field} 格式无效`);
  }
  const driver = meta.browser?.driver ?? meta.metadata?.page_driver;
  if (driver !== undefined && !["playwright","computer-use","agent"].includes(driver)) throw new Error("Skill 的 metadata.page_driver 无效");
  return {stageSkills: meta.stage_skills, driver, name: meta.name as string, version: String(version).slice(0, 64)};
}
export async function prepareDemoSkill(file: File) {
  if (!file.size || file.size > 12 * 1024 * 1024) throw new Error("请选择 12 MB 以内的非空 Skill 文件");
  const bytes = new Uint8Array(await file.arrayBuffer());
  const paths = new Set<string>();
  let manifest: Uint8Array, archive: Uint8Array;
  if (/\.md$/i.test(file.name)) {
    manifest = bytes;
    archive = zipSync({"SKILL.md": bytes}, {mtime: new Date(2000, 0, 1)});
  } else if (/\.zip$/i.test(file.name)) {
    let total = 0, count = 0;
    const roots = new Set<string>();
    const entries = unzipSync(bytes, {filter(entry) {
      total += entry.originalSize;
      if (++count > 1024 || total > 32 * 1024 * 1024) throw new Error("Skill 包内文件过多或过大");
      const path = entry.name.replace(/\/$/, ""), parts = path.split("/");
      if (parts.some(p => !p || p === "." || p === "..") || /[\\:<>|?*\x00-\x1f]/.test(path)) throw new Error("Skill 文件路径无效");
      if (parts.some(p => p === "__MACOSX" || p === ".DS_Store" || p.startsWith("._")) || entry.name.endsWith("/")) return false;
      roots.add(parts[0]);
      paths.add(path);
      if (parts.at(-1) !== "SKILL.md" || parts.length > 2) return false;
      if (entry.originalSize > maxManifest) throw new Error("SKILL.md 超过 512 KB");
      return true;
    }});
    const entry = entries["SKILL.md"] ?? (roots.size === 1 ? entries[[...roots][0] + "/SKILL.md"] : undefined);
    if (!entry) throw new Error("ZIP 根目录或唯一顶层文件夹中需要有 SKILL.md");
    manifest = entry;
    archive = bytes;
  } else throw new Error("请选择 Markdown 或 ZIP 文件");
  const meta = readManifest(manifest);
  const digest = bytesToHex(sha256(archive));
  const prefix = paths.has("SKILL.md") ? "" : ([...paths].find(p => p.endsWith("/SKILL.md") && p.split("/").length === 2)?.split("/")[0] ?? "") + "/";
  for (const [stage, path] of Object.entries(meta.stageSkills ?? {})) {
    if (!["review", "independent", "data_prepare", "repair", "smoke", "regression"].includes(stage)
        || typeof path !== "string" || !path.endsWith("/SKILL.md") || !paths.has(prefix + path)) {
      throw new Error(`stage_skills.${stage} 请指定包内子目录中的 SKILL.md`);
    }
  }
  const pageDriver = meta.driver ?? (paths.has(prefix+"references/playwright-execution.md") ? "playwright" : paths.has(prefix+"references/computer-use-execution.md") ? "computer-use" : "agent");
  return {...meta, pageDriver, digest, file: new File([new Uint8Array(archive)], meta.name + ".zip", {type:"application/zip"})};
}
