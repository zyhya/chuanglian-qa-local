import type { TestAccount, Ticket } from "./tickets";
import type { Database } from "./materials";
import services from "../../backend/assets/model-providers.json";
import bundledSkills from "../../backend/assets/workflow-skill-versions.json";

export const names = {
  projects: "项目",
  products: "产品",
  environments: "测试端环境",
  models: "模型",
  agents: "Agent",
} as const;
export type Kind = keyof typeof names;
export type ApiProvider = keyof typeof services;
export type Engine = AgentType | ApiProvider;
export type AgentType = "codex" | "zcode" | "opencode" | "claude" | "geminicli";
export type ApiProtocol = "openai-chat-completions" | "openai-responses";
export const runtimeNames: Record<AgentType, string> = {codex: "Codex", zcode: "ZCode", opencode: "OpenCode", claude: "Claude Code", geminicli: "Gemini CLI"};
export const engineNames = { codex: "Codex 本机登录", zcode: "ZCode 本机配置", opencode: "OpenCode 本机配置", claude: "Claude Code 本机配置", geminicli: "Gemini CLI 本机配置",
  ...Object.fromEntries(Object.entries(services).map(([id, s]) => [id, s.name])) } as Record<Engine, string>;
export const apiProviders = Object.keys(services) as ApiProvider[];
export function isApiProvider(engine: Engine | ""): engine is ApiProvider {
  return Object.hasOwn(services, engine);
}
export function supportsAgent(engine: Engine, agent: AgentType, protocol?: ApiProtocol | "") {
  if (engine === "custom") return agent === "zcode" || protocol === "openai-responses";
  return isApiProvider(engine) ? agent === "zcode" || "responses" in services[engine] : agent === engine;
}
export type PageDriver = 'computer-use' | 'playwright' | 'agent';
export type WorkflowSkill = { pageDriver?: PageDriver; id: number; name: string; version: string; digest: string; builtin: number; blobId?: string; packaged?: boolean };
export const demoSkillFileId = (skill: Pick<WorkflowSkill, "digest" | "blobId">) => skill.blobId ?? "skill-" + skill.digest;
export type ExecutorStatus = {
  id: number; name: string; agentType: AgentType; modelName: string; modelCode: string; skillName: string;
  skillVersion: string; skillDigest: string; isDefault: boolean; status: "ready" | "setup" | "disabled" | "checking" | "demo"; reason: string;
};
export function skillLabel(skill?: WorkflowSkill) {
  return skill ? [skill.name, skill.version, skill.digest.slice(0, 8), skill.pageDriver === "playwright" ? "无头 Playwright" : skill.pageDriver === "computer-use" ? "Computer Use 桌面" : ""].filter(Boolean).join(" · ") : "a-e2e-test-workflow";
}
export type Entry = {
  id: number;
  name: string;
  enabled: boolean;
  description?: string;
  executionGroup?: string;
  projectId?: number;
  productId?: number;
  terminal?: string;
  environment?: string;
  entry?: string;
  device?: string;
  testLoginCount?: number;
  probePath?: string;
  code?: string;
  effort?: string;
  modelId?: number;
  stageModels?: Record<string, number>;
  stageCodes?: Record<string, string>;
  stageEfforts?: Record<string, string>;
  engine?: Engine;
  baseUrl?: string;
  protocol?: ApiProtocol | "";
  agentType?: AgentType;
  hasApiKey?: boolean;
  verifiedAt?: number;
  verification?: string;
  skillId?: number | null;
  isDefault?: boolean;
  instructions?: string;
  databases?: Database[];
  versions?: string[];
};
export const stageModelLabels = {
  review: "需求与用例评审",
  data_prepare: "测试数据准备",
  smoke: "冒烟测试",
  regression: "完整回归",
  repair: "测试数据登记修复",
  defect_analysis: "缺陷代码分析",
} as const;
export type EntryInput = Omit<Entry, "id"> & { apiKey?: string };
export type EnvironmentLoginEdit = { accounts: TestAccount[]; sheet?: File; revision: number; removed: [string,string][] };
export type Catalog = Record<Kind, Entry[]> & { skills: WorkflowSkill[]; lastSkillId?: number; lastDeletedModelId?: number; demoInventoryId?: number; demoExamples?: Record<number, { productId: number; environmentId: number }> };
export type Execution = {
  agentId: number;
  agentName: string;
  instructions: string;
  modelId: number;
  modelName: string;
  code: string;
  effort: string;
  engine?: Engine;
  baseUrl?: string;
  protocol?: ApiProtocol | "";
  agentType?: AgentType;
  stageModels?: Record<string, { modelId: number; modelName: string; code: string; effort: string; engine: Engine; baseUrl?: string; protocol?: ApiProtocol | "" }>;
  skillId?: number;
  skillName?: string;
  pageDriver?: PageDriver;
  skillVersion?: string;
  skillDigest?: string;
};
export const efforts: Record<string, string> = {
  "": "跟随 CLI",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "极高",
  max: "Max",
  ultra: "Ultra",
};
export const emptyCatalog = (): Catalog => ({
  projects: [],
  products: [],
  environments: [],
  models: [],
  agents: [],
  skills: [],
});
export const sampleNames = [
  "订单中心",
  "用户中心",
  "商品服务",
  "运营后台",
  "消息服务",
  "支付网关",
];
export function initialCatalog(): Catalog {
  return {
    skills: bundledSkills.map((skill, index) => ({
      ...skill, id: index + 1, builtin: Number(index === 0), pageDriver: skill.pageDriver as PageDriver, packaged: true,
    })),
    products: [],
    environments: [],
    projects: sampleNames.map((name, i) => ({
      id: i + 1,
      name,
      enabled: true,
      description: "",
    })),
    models: [
      { id: 1, name: "Codex 默认模型", enabled: true, code: "", effort: "" },
      { id: 2, name: "DeepSeek", engine: "deepseek", enabled: true, code: "deepseek-flash", effort: "" },
      { id: 3, name: "ZCode 默认模型", engine: "zcode", enabled: true, code: "", effort: "" },
      { id: 4, name: "OpenCode 默认模型", engine: "opencode", enabled: true, code: "", effort: "" },
      { id: 5, name: "Claude Code 默认模型", engine: "claude", enabled: true, code: "", effort: "" },
      { id: 6, name: "Gemini CLI 默认模型", engine: "geminicli", enabled: true, code: "", effort: "" },
    ],
    agents: [
      {
        id: 1,
        name: "自动化测试 Agent",
        enabled: true,
        modelId: 1,
        isDefault: true,
        instructions: "",
      },
    ],
  };
}
export function migrateDemo(tickets: Ticket[], catalog: Catalog, lastProjectId = 0) {
  for (const preset of initialCatalog().skills) {
    const previous = catalog.skills.find(skill => skill.name === preset.name);
    if (!previous) {
      const id = Math.max(catalog.lastSkillId ?? 0, ...catalog.skills.map(skill => skill.id), 0) + 1;
      catalog.skills.push({...preset, id});
    } else if (previous.packaged || !previous.digest) {
      Object.assign(previous, {...preset, id: previous.id});
    }
  }
  for (const preset of initialCatalog().models.filter(m => m.engine)) {
    if (!catalog.lastDeletedModelId && !catalog.models.some(m => m.engine === preset.engine)) {
      catalog.models.push({...preset, id: Math.max(0, ...catalog.models.map(m => m.id)) + 1});
    }
  }
  const first = availableAgents(catalog)[0];
  if (first && !catalog.agents.some(a => a.enabled && a.isDefault)) first.isDefault = true;
  const versions = new Map(catalog.products.map(p => [p.id, new Set(p.versions ?? [])]));
  for (const ticket of tickets) {
    if (ticket.productId && ticket.version) versions.get(ticket.productId)?.add(ticket.version);
    const bound = catalog.projects.find(p => p.id === ticket.projectId);
    if (bound) {
      ticket.project = bound.name;
      continue;
    }
    if (ticket.projectId || !ticket.project) continue;
    let project = catalog.projects.find(
      (p) => p.name.toLowerCase() === ticket.project.trim().toLowerCase(),
    );
    if (!project) {
      project = {
        id: Math.max(lastProjectId, ...catalog.projects.map((p) => p.id)) + 1,
        name: ticket.project.trim(),
        enabled: true,
        description: "",
      };
      catalog.projects.push(project);
    }
    ticket.projectId = project.id;
    ticket.project = project.name;
  }
  for (const p of catalog.products) p.versions = [...versions.get(p.id)!];
}
export function availableAgents(catalog: Catalog) {
  return catalog.agents.filter(
    (a) =>
      a.enabled && catalog.models.some(m => m.id === a.modelId && m.enabled && supportsAgent(m.engine || "codex", a.agentType || "codex", m.protocol)),
  ).sort((a,b) => Number(!!b.isDefault) - Number(!!a.isDefault) || a.id - b.id);
}
export function agentSkill(catalog: Catalog, agent?: Entry) {
  return agent?.skillId ? catalog.skills.find(s => s.id === agent.skillId) : catalog.skills.find(s => s.builtin);
}
export function skillBinding(skill?: WorkflowSkill) {
  return { pageDriver: skill?.pageDriver, skillId: skill?.id, skillName: skill?.name, skillVersion: skill?.version, skillDigest: skill?.digest };
}
export function syncDemoSkills(catalog: Catalog, tickets: {execution?: Execution}[]) {
  const ordered = [...catalog.skills].sort((a, b) => b.id - a.id);
  const current = new Map<string, WorkflowSkill>();
  const bindings = new Map<number, WorkflowSkill>();
  const obsolete: WorkflowSkill[] = [];
  for (const skill of ordered) {
    const latest = current.get(skill.name);
    if (latest) {
      if (skill.builtin) latest.builtin = skill.builtin;
      obsolete.push(skill);
    }
    else current.set(skill.name, skill);
    bindings.set(skill.id, latest ?? skill);
    catalog.lastSkillId = Math.max(catalog.lastSkillId ?? 0, skill.id);
  }
  catalog.skills = [...current.values()].sort((a, b) => b.builtin - a.builtin || b.id - a.id);
  for (const agent of catalog.agents) {
    const skill = bindings.get(agent.skillId ?? 0);
    if (skill) agent.skillId = skill.id;
  }
  for (const {execution} of tickets) {
    const skill = bindings.get(execution?.skillId ?? 0);
    if (skill && execution) Object.assign(execution, skillBinding(skill));
  }
  return obsolete;
}
export function executionFor(catalog: Catalog, agentId?: number): Execution {
  const enabled = availableAgents(catalog);
  const agent = agentId === undefined ? enabled[0] : enabled.find((a) => a.id === agentId);
  const model = catalog.models.find((m) => m.id === agent?.modelId);
  if (!agent || !model) throw new Error("请选择已启用并绑定可用模型的 Agent");
  const skill = agentSkill(catalog, agent);
  return {
    agentId: agent.id,
    agentName: agent.name,
    instructions: agent.instructions || "",
    modelId: model.id,
    modelName: model.name,
    code: model.code || "",
    effort: model.effort || "",
    engine: model.engine || "codex",
    ...(model.engine === "custom" ? {baseUrl: model.baseUrl, protocol: model.protocol} : {}),
    agentType: agent.agentType || "codex",
    stageModels: { ...Object.fromEntries(Object.entries(agent.stageCodes || {}).map(([stage, code]) => [stage, {
      modelId: model.id, modelName: model.name, code, effort: agent.stageEfforts?.[stage] ?? model.effort ?? "", engine: model.engine || "codex",
      baseUrl: model.baseUrl, protocol: model.protocol
    }])), ...Object.fromEntries(Object.entries(agent.stageModels || {}).flatMap(([stage, id]) => {
      const m = catalog.models.find(row => row.id === id && row.enabled);
      return m ? [[stage, { modelId: m.id, modelName: m.name, code: m.code || "", effort: m.effort || "",
        engine: m.engine || "codex", baseUrl: m.baseUrl, protocol: m.protocol }]] : [];
    })) },
    ...skillBinding(skill),
  };
}
export function saveDemoEntry(
  catalog: Catalog,
  kind: Kind,
  data: EntryInput,
  id?: number,
  lastProjectId = 0,
): Entry {
  const rows = catalog[kind];
  if (id && !rows.some((r) => r.id === id)) throw new Error("配置已不存在");
  if (
    rows.some(
      (r) =>
        r.id !== id && r.name.toLowerCase() === data.name.trim().toLowerCase() && (kind !== "products" || r.projectId === data.projectId) && (kind !== "environments" || r.productId === data.productId),
    )
  )
    throw new Error("名称已存在，请更换名称");
  if (
    kind === "agents" &&
    !catalog.models.some(
      (m) => m.id === data.modelId && (!data.enabled || m.enabled),
    )
  )
    throw new Error("请选择已启用的模型");
  if (kind === "agents") {
    for (const [stage, modelId] of Object.entries(data.stageModels || {})) {
      if (!(stage in stageModelLabels) || !catalog.models.some(m => m.id === modelId &&
        (!data.enabled || m.enabled) && supportsAgent(m.engine || "codex", data.agentType || "codex", m.protocol)
        && (stage !== "defect_analysis" || supportsAgent(m.engine || "codex", "codex", m.protocol)))) {
        throw new Error("请选择与 Agent 兼容的已启用阶段模型");
      }
    }
  }
  if (
    kind === "models" &&
    !data.enabled &&
    catalog.agents.some((a) => (a.modelId === id || Object.values(a.stageModels || {}).includes(id!)) && a.enabled)
  )
    throw new Error(
      "有已启用的 Agent 正在使用此模型，请先调整该 Agent 的模型或停用 Agent",
    );
  const previous = kind === "models" && id ? rows.find(r => r.id === id) : undefined;
  const sameModel = previous && (previous.engine || "codex") === (data.engine || "codex")
    && (["code", "protocol", "baseUrl", "effort"] as const).every(k => (previous[k] || "") === (data[k] || ""));
  const row = {
    ...(sameModel ? {verifiedAt: previous.verifiedAt, verification: previous.verification} : {}),
    ...data,
    ...(kind === "products" && id ? { versions: rows.find(r => r.id === id)?.versions } : {}),
    name: data.name.trim(),
    id: id ?? Math.max(kind === "projects" ? lastProjectId : kind === "models" ? catalog.lastDeletedModelId ?? 0 : 0, ...rows.map((r) => r.id)) + 1,
  };
  catalog[kind] = id
    ? rows.map((r) => (r.id === id ? row : r))
    : [...rows, row];
  if (kind === "agents") {
    if (row.isDefault && row.enabled) catalog.agents.forEach(a => { a.isDefault = a.id === row.id; });
    if (!row.enabled) row.isDefault = false;
    const first = availableAgents(catalog)[0];
    if (first) first.isDefault = true;
  }
  return row;
}

export const terminalNames: Record<string,string> = {admin:"管理后台",student:"学员端",teacher:"教师端",web:"Web",h5:"H5",miniapp:"小程序",native:"App",api:"API"};
