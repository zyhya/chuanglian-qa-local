<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import {
  Activity,
  Bug,
  Bot,
  Bell,
  Shield,
  Boxes,
  CalendarDays,
  Check,
  CircleAlert,
  ChevronRight,
  ChevronDown,
  ChevronsUpDown,
  ClipboardList,
  Cpu,
  Folder,
  LayoutDashboard,
  ListChecks,
  Menu,
  LogOut,
  Plus,
  X,
  Settings,
  UsersRound,
} from "lucide-vue-next";
import Trend from "./Trend.vue";
import TicketList from "./TicketList.vue";
import TicketForm from "./TicketForm.vue";
import {
  clearTicketDraft, deleteServerDraft, draftChangeEvent, draftRow, migrateTicketDraft,
  readTicketDraft, ticketDraftKey, type DraftRow, type DraftSubmission,
} from "./ticketDraft";
import TicketDetails from "./TicketDetails.vue";
import StandaloneTicketPage from "./StandaloneTicketPage.vue";
import TicketChatDrawer from "./TicketChatDrawer.vue";
import { demoRegression, demoRegressionOptions, type RegressionInput } from "./regression";
import ManualExecution from "./ManualExecution.vue";
import DeliverySelectionModal from "./DeliverySelectionModal.vue";
import Modal from "./Modal.vue";
import SubmitterAccounts from "./SubmitterAccounts.vue";
import RoleManagement from "./RoleManagement.vue";
import SubmitterWorkspace from "./SubmitterWorkspace.vue";
import AccountSettings from "./AccountSettings.vue";
import { personalMenus, type User } from "./access";
import CatalogPage from "./CatalogPage.vue";
import ExecutorStatusPanel from "./ExecutorStatus.vue";
import UsageDashboard from "./UsageDashboard.vue";
import ProductLibrary from "./ProductLibrary.vue";
import ProductDatasets from "./ProductDatasets.vue";
import {renameRelease} from "./productCases";
import { archiveDemo, changed, checkDemoCaseTypes, choices, demoAcceptance, demoAwaitingStart, primaryRef, seedLibrary, startReviewedDemo } from "./quality";
import ProductVersions from "./ProductVersions.vue";
import { api, hostedPreview } from "./api";
import { useTeamChanges } from "./changes";
import { createUuid } from "./uuid";
import {
  storeBlobs,
  type Database,
  type DatabaseInput,
  type Upload,
  type Attachment,
} from "./materials";
import {
  emptyCatalog,
  initialCatalog,
  migrateDemo,
  saveDemoEntry,
  executionFor,
  demoSkillFileId,
  syncDemoSkills,
  type Catalog,
  type Entry,
  type EntryInput,
  type EnvironmentLoginEdit,
  type Kind,
  type WorkflowSkill,
  type AgentType, type ExecutorStatus, agentSkill,
} from "./catalog";
const props = defineProps<{ user?: User }>();
const emit = defineEmits<{ signedOut: []; profileUpdated: [name: string]; passwordChanged: [] }>();
import {
  blank,
  formatId,
  formatTicketTime,
  ticketSubmission,
  type Fields,
  type TicketDraft,
  type Space,
  ticketStatus,
  type TicketFilter,
  type StageSnapshot,
  type Ticket,
  ticketSections, type TicketSection,
  type TicketRow,
  type ExecutionMode,
  type ExecutionOptions,
  type Dashboard,
  type RepositoryUpdate,
} from "./tickets";
import { activeDemoReview, stopDemoReview, demoExecutionOptions, demoRequirementQa, resumeDemoBatch, retryDemoSmoke, continueDemoRegression } from "./demoDossier";
import { advanceDemoQueue, newDemo, seedTickets, prepareDemoExamples, completeSampleTicket } from "./demo";
const workspaceItems = [
  { id: "home", name: "工作台", icon: LayoutDashboard },
  { id: "tickets", name: "提测列表", icon: ClipboardList },
  { id: "case-list", name: "用例列表", icon: ListChecks },
  { id: "defect-list", name: "缺陷列表", icon: Bug },
  { id: "my-tickets", name: "我的提测", icon: ClipboardList },
  { id: "notifications", name: "消息通知", icon: Bell },
] as const;
const managementItems = [
  { id: "projects", name: "项目管理", icon: Folder },
  { id: "models", name: "模型配置", icon: Cpu },
  { id: "agents", name: "Agent 配置", icon: Bot },
  { id: "runner", name: "执行器状态", icon: Cpu },
  { id: "usage", name: "Token 使用", icon: Activity },
] as const;
const systemItems = [
  { id: "accounts", name: "账号管理", icon: UsersRound },
  { id: "roles", name: "角色管理", icon: Shield },
] as const;
const nav = [...workspaceItems, ...managementItems, ...systemItems];
function canOpen(id: string) {
  if (id === "usage") return !demo.value && props.user?.role === "superadmin";
  if (space.value === "demo" && id === "my-tickets" && props.user?.role !== "submitter") return true;
  return props.user?.role === "submitter" ? Boolean(props.user.menus?.includes(id)) : !personalMenus.includes(id);
}
const workspaceNav = computed(() => workspaceItems.filter(item => canOpen(item.id)));
const managementNav = computed(() => managementItems.filter(item => canOpen(item.id)));
const systemNav = computed(() => systemItems.filter(item => canOpen(item.id)));
const hasMenus = computed(() => nav.some(item => canOpen(item.id)));
const unread = ref(0);
const accountSettings = ref(false);
type Page = (typeof nav)[number]["id"];
const key = "chuanglian.qa.demo.v1";
type DemoData = { anchor: number; tickets: Ticket[]; catalog?: Catalog; lastProjectId?: number };
type StoredDemoData = Omit<DemoData, "tickets"> & { tickets: (Omit<Ticket, "project"> & { project?: string })[] };
const demoCatalog = ref<Catalog>(initialCatalog()),
  teamCatalog = ref<Catalog>(emptyCatalog());
const signingOut = ref(false);
const page = ref<Page>("home"),
  space = ref<Space>("demo"),
  selectedId = ref(0),
  ticketSection = ref<TicketSection>("details");
const reportRef = ref<string>();
const projectId = ref<number>(),
  productId = ref<number>();
const libraryPage = ref(false), versionsPage = ref(false), datasetsPage = ref(false),
  selectedVersion = ref<string>();
const mobile = ref(false),
  picker = ref(false),
  pickerEl = ref<HTMLElement>(),
  form = ref(false),
  initial = ref<TicketDraft>(),
  toast = ref<{ text: string; type: "success" | "error" }>(),
  search = ref(""),
  filter = ref<TicketFilter>("all"),
  pageNum = ref(1);
const time = ref(Date.now()),
  anchor = ref(Date.now()),
  custom = ref<Ticket[]>([]),
  real = ref<TicketRow[]>([]);
const detail = ref<Ticket>(),
  total = ref(0),
  dashboard = ref<Dashboard>(),
  catalogReady = ref(false);
const projectCounts = ref<Record<number, number>>({});
const loading = ref(false),
  error = ref(""),
  available = ref(false),
  runner = ref({
    name: "Codex",
    online: false,
    seen: 0,
    note: "连接 Python 服务后显示执行状态",
    modelOptions: [] as string[],
    localServices: null as AgentType[] | null,
    agentOptions: null as AgentType[] | null,
    profiles: [] as ExecutorStatus[],
    checkedAt: 0,
  });
let submitKey = "",
  tick: number,
  notifier: number;
const demo = computed(() => space.value === "demo");
const submissionDraftKey = computed(() => ticketDraftKey(space.value, props.user));
const resumeDraft = ref(false);
const selectedDraftId = ref<string>();
const teamDrafts = ref<DraftRow[]>([]);
const localDraft = ref<DraftRow>();
const demoPersonal = computed(() => demo.value && page.value === "my-tickets");
const demoOwner = ref(read("chuanglian.qa.demo.owner", "周宁"));
watch(demoOwner, owner => {
  try { localStorage.setItem("chuanglian.qa.demo.owner", JSON.stringify(owner)); } catch {}
});
const isLocal = !hostedPreview;
const catalog = computed(() =>
  demo.value ? demoCatalog.value : teamCatalog.value,
);
const demoCapabilities = ref<{ agentOptions: AgentType[] | null; localServices: AgentType[] | null; modelOptions: string[] }>({
  agentOptions: null, localServices: null, modelOptions: [],
});
const workspaceCapabilities = computed(() => demo.value ? demoCapabilities.value : runner.value);
const runnerRefresh = ref(0);
watch(() => {
  if (!demo.value) return "";
  void runnerRefresh.value;
  if (form.value) return "submission";
  return page.value === "agents" || page.value === "models" ? page.value : "";
}, async (needed, _, cleanup) => {
  if (!needed) return;
  if (!isLocal) {
    demoCapabilities.value = { agentOptions: ["codex", "zcode", "opencode", "claude", "geminicli"], localServices: ["codex", "zcode", "opencode", "claude", "geminicli"], modelOptions: [] };
    return;
  }
  const controller = new AbortController();
  cleanup(() => controller.abort());
  try {
    const data = await api("runner?models=true", "GET", undefined, controller.signal);
    if (!controller.signal.aborted) demoCapabilities.value = data;
  } catch {
    if (!controller.signal.aborted) demoCapabilities.value = {agentOptions: [], localServices: [], modelOptions: []};
  }
}, { immediate: true });
const profilesLoaded = ref(false);
const runnerLoading = ref(false);
const statusProfiles = computed<ExecutorStatus[]>(() => {
  if (!demo.value) return runner.value.profiles;
  return catalog.value.agents.map(a => {
    const model = catalog.value.models.find(m => m.id === a.modelId);
    const skill = agentSkill(catalog.value, a);
    return {id:a.id, name:a.name, agentType:a.agentType || "codex", isDefault:!!a.isDefault,
      modelName:model?.name || "", modelCode:model?.code || "", skillName:skill?.name || "a-e2e-test-workflow",
      skillVersion:skill?.version || "", skillDigest:skill?.digest || "", status:a.enabled ? "demo" : "disabled", reason:""};
  });
});
const catalogKind = computed<Kind | undefined>(() => {
  if (page.value === "projects") {
    if (productId.value !== undefined && !versionsPage.value && !libraryPage.value) return "environments";
    return projectId.value === undefined ? "projects" : "products";
  }
  if (page.value === "models" || page.value === "agents") return page.value;
});
const currentProject = computed(() =>
  catalog.value.projects.find((entry) => entry.id === projectId.value),
);
const currentProduct = computed(() =>
  catalog.value.products.find(
    (entry) => entry.id === productId.value && entry.projectId === projectId.value,
  ),
);
const catalogParent = computed(() =>
  productId.value !== undefined ? currentProduct.value : currentProject.value,
);
const projectSection = computed(() => catalogKind.value === "products" || catalogKind.value === "environments");
function productsHref(id: number) {
  return `#${space.value}/projects/${id}/products`;
}
function versionsHref(entry: Entry) {
  return `${productsHref(entry.projectId!)}/${entry.id}/versions`;
}
const catalogChildHref = computed(() => {
  if (catalogKind.value === "projects") return (entry: Entry) => productsHref(entry.id);
  const parent = currentProject.value;
  if (catalogKind.value === "products" && parent)
    return (entry: Entry) => `${productsHref(parent.id)}/${entry.id}/environments`;
});
const teamUnavailable = computed(() => !demo.value && !available.value);
function demoTicketsAt(tickets: Ticket[], seedAt: number, catalog: Catalog, at: number) {
  const samples = seedTickets(seedAt, catalog).filter(s => !tickets.some(t => t.id === s.id));
  return advanceDemoQueue([...tickets, ...samples], at, catalog);
}
function demoTask(ticket: Ticket, at: number) {
  const review = activeDemoReview(ticket, at);
  const supplement = ticket.designSupplementStatus;
  const supplementActive = supplement === "queued" || supplement === "running";
  const executionStatus = review?.status ?? (supplementActive ? supplement : ticket.status);
  const smokeOutcome = supplement && (ticket.status === "passed" || ticket.status === "failed" || ticket.status === "blocked")
    ? ticket.status : undefined;
  const active = executionStatus === "queued" || executionStatus === "running";
  const target = review ? `b${review.id}@${review.continuedAt ?? review.created}` : `t${ticket.retryAt ?? ticket.created}@${ticket.continuedAt ?? 0}`;
  return { executionStatus, smokeOutcome, resultSuite: ticket.resultSuite ?? ticket.suite,
    stopTarget: active && (review || !supplementActive) ? target : null, queueOnly: executionStatus === "queued" };
}
const demoRecords = computed(() => demoTicketsAt(custom.value, anchor.value, demoCatalog.value, time.value)
  .map(t => ({ ...t, ...demoTask(t, time.value), requirementQa: demoRequirementQa(t) })));
const demoOwners = computed(() => [...new Set(demoRecords.value.map(t => t.owner))]);
const records = computed(() => (demo.value ? demoRecords.value.map(t => ({...t, status: t.executionStatus ?? t.status})) : real.value));
const selected = computed(() => {
  if (!demo.value) return detail.value?.id === selectedId.value ? detail.value : undefined;
  const ticket = demoRecords.value.find(t => t.id === selectedId.value);
  if (!ticket) return;
  void changed.value;
  return {
    ...ticket,
    acceptance: demoAcceptance(ticket),
    relatedRegressions: demoRecords.value.filter(child => child.sourceTicketId === ticket.id)
      .map(({ id, status, version, title, created }) => ({ id, status, version, title, created })),
  };
});
const reviewingQuestions = computed(() => selectedId.value > 0 && ticketSection.value === "questions");
const detailRefresh = ref(0);
function refreshTicketDetail() {
  if (demo.value) time.value = Date.now();
  else detailRefresh.value++;
}
function startDemoTicketTesting(ticket: Ticket) {
  if (!demo.value || !demoAwaitingStart(ticket)) return;
  startReviewedDemo(ticket);
  time.value = Date.now();
  listRefresh.value++;
  notify(`${formatId(ticket.id)} 已开始测试`);
}
const team = computed(() => isLocal && !demo.value && canOpen(page.value) && !personalMenus.includes(page.value));
const { ready, revisions, subscribedTicket } = useTeamChanges(team, selectedId);
const title = computed(() => {
  if (libraryPage.value) return "用例库与回归套件";
  if (datasetsPage.value) return "测试数据管理";
  if (versionsPage.value) return "版本管理";
  if (catalogKind.value === "products") return "产品管理";
  if (catalogKind.value === "environments") return "测试端环境";
  return page.value === "home"
    ? "提测工作台"
    : nav.find((n) => n.id === page.value)!.name;
});
const filtered = computed(() => {
  const selectedStatus = filter.value;
  if (selectedStatus === "draft") return [];
  const term = search.value.trim().toLowerCase();
  const failureFilter = selectedStatus === "failed" || selectedStatus === "blocked" || selectedStatus.endsWith("_failed");
  if (selectedStatus === "passed" || failureFilter) void changed.value;
  return demoRecords.value.filter((t) => {
    if (demoPersonal.value && t.owner !== demoOwner.value) return false;
    if (term && ![t.title, t.project, t.version, t.owner, formatId(t.id)]
      .some(v => v.toLowerCase().includes(term))) return false;
    const awaitingStart = t.status === "blocked" && t.reviewPreflightState === "awaiting_start";
    const matchesExecution = selectedStatus === "all" || selectedStatus === t.executionStatus
      || (selectedStatus === "queued" && awaitingStart)
      || selectedStatus === ticketStatus(t.smokeOutcome ?? t.executionStatus, t.resultSuite);
    const checkAcceptance = failureFilter ? matchesExecution : selectedStatus === "passed" && !matchesExecution;
    if (checkAcceptance && (t.status === "failed" || t.status === "blocked")) {
      const state = demoAcceptanceRows.value.get(t.id)?.state;
      if (state === "manual" || state === "retested") return selectedStatus === "passed";
    }
    return matchesExecution;
  });
});
const filteredDrafts = computed(() => {
  const draft = localDraft.value;
  if (!draft || page.value === "home" || !["all", "draft"].includes(filter.value)) return [];
  const term = search.value.trim().toLowerCase();
  return !term || [draft.title, draft.project, draft.version, draft.owner].some(value => value.toLowerCase().includes(term))
    ? [draft] : [];
});
const recordCount = computed(() =>
  demo.value ? filtered.value.length + filteredDrafts.value.length : total.value,
);
const perPage = computed(() => (page.value === "home" ? 5 : 10)),
  pages = computed(() =>
    Math.max(1, Math.ceil(recordCount.value / perPage.value)),
  ),
  cur = computed(() => Math.min(pageNum.value, pages.value)),
  demoPage = computed(() => demo.value && !selectedId.value && !form.value &&
    ["home", "tickets", "my-tickets"].includes(page.value)
    ? filtered.value.slice(Math.max(0, (cur.value - 1) * perPage.value - filteredDrafts.value.length),
      cur.value * perPage.value - filteredDrafts.value.length) : []);
const visibleDrafts = computed(() => page.value === "home" ? undefined
  : demo.value ? filteredDrafts.value.slice((cur.value - 1) * perPage.value, cur.value * perPage.value) : teamDrafts.value);
const listRefresh = ref(0);
const demoAcceptanceRows = ref(new Map<number, ReturnType<typeof demoAcceptance>>());
// The dashboard and both lists use the same acceptance snapshots.
watch(() => JSON.stringify([page.value, listRefresh.value, changed.value,
  demo.value ? demoRecords.value.map(t => [t.id, t.updated, t.status, t.executionStatus]) : []]), () => {
  demoAcceptanceRows.value = new Map(demo.value ? demoRecords.value.map(t => [t.id, demoAcceptance(t)]) : []);
}, { immediate: true });
const trendRecords = computed<TicketRow[]>(() => demo.value ? records.value.map(ticket => {
  const state = demoAcceptanceRows.value.get(ticket.id)?.state;
  if (state === "manual" || state === "retested") return { ...ticket, status: "passed" as const };
  if (ticket.status === "blocked" && ticket.reviewPreflightState === "awaiting_start") return { ...ticket, status: "queued" as const };
  return ticket;
}) : records.value);
const visible = computed<TicketRow[]>(() => demo.value
  ? demoPage.value.map(t => ({ ...t, status: t.executionStatus, agentName: t.execution?.agentName,
      acceptance: demoAcceptanceRows.value.get(t.id) }))
  : real.value);
const selectionDemoTicket = computed(() => demo.value && selectionTicket.value
  ? demoRecords.value.find(ticket => ticket.id === selectionTicket.value!.id) : undefined);
function deliverySelectionExecuted() {
  listRefresh.value++;
  if (selectedId.value) detailRefresh.value++;
}
watch(selected, t => {
  if (demoPersonal.value && t) demoOwner.value = t.owner;
});
const day = computed(() =>
  new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "long",
    day: "numeric",
    weekday: "long",
    timeZone: "Asia/Shanghai",
  }).format(time.value),
);
function read<T>(name: string, fallback: T): T {
  try {
    return JSON.parse(localStorage.getItem(name) || "null") ?? fallback;
  } catch {
    return fallback;
  }
}
function sync() {
  const [s, p, id, section, child, childSection, version] = location.hash.slice(1).split("/");
  space.value =
    props.user?.role === "submitter" || s === "team" ||
    (!s &&
      read<Space>("chuanglian.space", isLocal ? "team" : "demo") === "team")
      ? "team"
      : "demo";
  const oldCatalog = p === "products" || p === "environments";
  const oldReports = p === "reports";
  const ticketId = Number(id) || 0;
  if (oldCatalog) history.replaceState(null, "", `#${space.value}/projects`);
  if (oldReports)
    history.replaceState(null, "", `#${space.value}/tickets${ticketId ? `/${ticketId}/report` : ""}`);
  const requested = p === "submitters" ? "accounts" : oldCatalog ? "projects" : oldReports ? "tickets" : nav.find((n) => n.id === p)?.id;
  if (/^[1-9][0-9]{0,15}$/.test(id ?? "") && ["tickets", ...personalMenus].includes(p) && !canOpen(p)) {
    const personal = personalMenus.find(menu => canOpen(menu));
    if (personal) {
      const suffix = [section, child].filter(Boolean).join("/");
      history.replaceState(null, "", `#team/${personal}/${id}${suffix ? '/' + suffix : ''}`);
      sync();
      return;
    }
  }
  if (!requested || !canOpen(requested)) {
    const fallback = nav.find(n => canOpen(n.id))?.id;
    if (!fallback) return;
    if (fallback && p !== fallback) {
      history.replaceState(null, "", `#${space.value}/${fallback}`);
      sync();
      return;
    }
  }
  page.value = requested ?? "home";
  projectId.value = p === "projects" && section === "products" ? Number(id) : undefined;
  versionsPage.value = projectId.value !== undefined && childSection === "versions";
  libraryPage.value = projectId.value !== undefined && childSection === "library";
  datasetsPage.value = projectId.value !== undefined && childSection === "datasets";
  productId.value = projectId.value !== undefined && (libraryPage.value || versionsPage.value || datasetsPage.value || childSection === "environments") ? Number(child) : undefined;
  selectedVersion.value = undefined;
  if (versionsPage.value && version) {
    try {
      selectedVersion.value = decodeURIComponent(version);
    } catch {}
  }
  selectedId.value = p === "tickets" || p === "home" || p === "case-list" || p === "defect-list"
    || demoPersonal.value || oldReports ? ticketId : 0;
  form.value = p === "tickets" && id === "new";
  resumeDraft.value = form.value && section === "draft";
  selectedDraftId.value = resumeDraft.value && child && /^[a-f0-9-]{36}$/i.test(child) ? child : undefined;
  if (form.value) {
    submitKey ||= createUuid();
  } else {
    submitKey = "";
    initial.value = undefined;
  }
  ticketSection.value = oldReports ? "report" : p === "case-list" ? "cases" : p === "defect-list" ? "defects"
    : Object.hasOwn(ticketSections, section) ? section as TicketSection : "details";
  reportRef.value = undefined;
  if ((p === "tickets" || demoPersonal.value) && section === "report" && child) {
    try { reportRef.value = decodeURIComponent(child); } catch {}
  }
  mobile.value = picker.value = false;
  requestAnimationFrame(()=>window.scrollTo({top:0,left:0}));
  try {
    localStorage.setItem("chuanglian.space", JSON.stringify(space.value));
    // 首次打开示例提测单就固定生成时间，避免刷新后同一批次的人工通过记录失效。
    if (demo.value && selectedId.value && localStorage.getItem(key) === null) {
      localStorage.setItem(key, JSON.stringify({ anchor: anchor.value, tickets: [] } satisfies DemoData));
    }
  } catch {}
}
function go(s: Space, p: Page, id?: number, report = false) {
  location.hash = [
    s,
    p,
    ...(id ? [id] : []),
    ...(report ? ["report"] : []),
  ].join("/");
  sync();
}
function navigate(p: Page, k: TicketFilter = "all") {
  filter.value = k;
  search.value = "";
  pageNum.value = 1;
  go(space.value, p);
}
function selectStandaloneTicket(id: number) {
  go(space.value, page.value, id || undefined);
}
function switchSpace(s: Space) {
  filter.value = "all";
  search.value = "";
  pageNum.value = 1;
  go(s, page.value);
}
function demoData(): Required<DemoData> {
  const saved = read<StoredDemoData>(key, { anchor: anchor.value, tickets: [] });
  const catalog = { ...initialCatalog(), ...saved.catalog };
  const lastProjectId = saved.lastProjectId ?? 0;
  const tickets = saved.tickets.map(t => ({ ...t, project: t.project ?? "" }));
  prepareDemoExamples(catalog);
  tickets.forEach(t => completeSampleTicket(t, catalog));
  migrateDemo(tickets, catalog, lastProjectId);
  return { ...saved, tickets, catalog, lastProjectId };
}
function removeDemoSkillFiles(skills: Pick<WorkflowSkill, "digest" | "blobId">[]) {
  void storeBlobs([], skills.filter(s => s.digest).map(demoSkillFileId))
    .catch(() => console.warn("无法清理浏览器中的旧 Skill 文件"));
}
function loadSaved() {
  const saved = demoData();
  const obsolete = syncDemoSkills(saved.catalog, saved.tickets);
  if (obsolete.length) {
    persistDemo(saved);
    removeDemoSkillFiles(obsolete);
    return;
  }
  anchor.value = saved.anchor;
  custom.value = saved.tickets;
  demoCatalog.value = saved.catalog;
}
function persistDemo(saved: Required<DemoData>) {
  const projectIds = new Set(saved.catalog.projects.map(p => p.id));
  const tickets = saved.tickets.map(t => projectIds.has(t.projectId ?? 0) ? { ...t, project: undefined } : t);
  localStorage.setItem(key, JSON.stringify({ ...saved, tickets }));
  anchor.value = saved.anchor;
  custom.value = saved.tickets;
  demoCatalog.value = saved.catalog;
}
function repositorySaved({ ticketId, gitRepo, gitRef }: RepositoryUpdate) {
  if (demo.value) {
    const saved = demoData();
    const original = saved.tickets.find(t => t.id === ticketId)
      ?? seedTickets(saved.anchor, saved.catalog).find(t => t.id === ticketId);
    if (!original || original.gitRepo) return;
    saved.tickets = [{ ...original, gitRepo, gitRef }, ...saved.tickets.filter(t => t.id !== ticketId)];
    persistDemo(saved);
  } else if (detail.value?.id === ticketId) {
    detail.value = { ...detail.value, gitRepo, gitRef };
  }
}
function appendDemoEnvironments({ ticketId, environmentIds }: { ticketId: number; environmentIds: number[] }) {
  if (!demo.value) return;
  const saved = demoData();
  const original = saved.tickets.find(t => t.id === ticketId)
    ?? seedTickets(saved.anchor, saved.catalog).find(t => t.id === ticketId);
  if (!original) return;
  const existing = original.environmentIds ?? [];
  const additions = environmentIds.filter(id => !existing.includes(id));
  if (!additions.length) return;
  const ids = [...existing, ...additions];
  const updated = {
    ...original,
    environmentIds: ids,
    auxiliaryEnvironmentIds: [...new Set([...(original.auxiliaryEnvironmentIds ?? []), ...additions])],
    testEnvironments: saved.catalog.environments.filter(env => ids.includes(env.id)),
  };
  saved.tickets = [updated, ...saved.tickets.filter(t => t.id !== ticketId)];
  persistDemo(saved);
  time.value = Date.now();
  listRefresh.value++;
}
function saveDemoVersion(productId: number, name: string, previous?: string) {
  const saved = demoData();
  const product = saved.catalog.products.find(p => p.id === productId);
  if (!product) throw new Error("产品不存在");
  const names = product.versions ?? [];
  if (previous && !names.includes(previous)) throw new Error("版本已被修改，请刷新列表后再编辑");
  if (previous !== name && names.includes(name)) throw new Error("当前产品已存在相同版本号");
  product.versions = [name, ...names.filter(n => n !== previous && n !== name)];
  if (previous && previous !== name) {
    for (const t of seedTickets(saved.anchor,saved.catalog)) {
      if(t.productId===productId && t.version===previous && !saved.tickets.some(row=>row.id===t.id)) saved.tickets.push(t);
    }
    for (const t of saved.tickets) if (t.productId === productId && t.version === previous) t.version = name;
    renameRelease(saved.catalog,productId,previous,name);
  }
  persistDemo(saved);
}
const searchTerm = ref("");
watch(search, (value, _, cleanup) => {
  const timer = window.setTimeout(() => {
    searchTerm.value = value.trim();
    pageNum.value = 1;
  }, 200);
  cleanup(() => clearTimeout(timer));
});
watch([filter, demoOwner], () => {
  pageNum.value = 1;
});
const listRoute = computed(() =>
  !selectedId.value &&
  !form.value &&
  ["home", "tickets"].includes(page.value)
    ? page.value
    : "",
);
const loadedKinds = new Set<string>();
const configKinds = computed(() =>
  form.value
    ? "projects,products,environments,models,agents"
    : selectedId.value && (["case-list", "defect-list"].includes(page.value) || ["environment","report","runs","defects"].includes(ticketSection.value)) ? "projects,products,environments"
    : catalogKind.value === "products" ? (libraryPage.value ? "products,projects,environments" : "products,projects")
    : catalogKind.value === "environments" ? "environments,products,projects"
    : (catalogKind.value === "agents" || catalogKind.value === "models")
      ? "agents,models"
      : catalogKind.value || "",
);
function failed(e: unknown) {
  error.value = (e as Error).message || "Python 服务暂未连接";
}
function demoStageFor(row: TicketRow): StageSnapshot {
  const t = demoRecords.value.find(t => t.id === row.id);
  if (t && demoAwaitingStart(t)) return {
    stage: "用例已评审，待开始测试",
    detail: "开发交付并确认测试版本就绪后，在提测详情点击开始测试。",
  };
  if (row.reviewPreflightState === "checking")
    return {stage: "执行前检查中", detail: "两轮用例评审已通过，示例检查通过后自动继续。"};
  const review = t && activeDemoReview(t);
  if (review) return {stage: review.status === "queued" ? "等待评审" : "需求及用例评审", detail: review.note};
  if (t?.sourceTicketId && row.status==="running") return {stage:t.events.at(-1)?.text || "回归执行中", detail:"沿用原单评审，模拟执行已冻结用例。"};
  const stage = row.status === "queued" ? "等待执行器领取" : row.status === "running" ? "模拟测试中"
    : t?.result?.files.length ? "报告已生成" : row.status === "blocked" ? "执行已阻塞" : "执行已结束";
  const counts = t?.result?.counts;
  const summary = counts && row.status !== "queued" && row.status !== "running"
    ? `实测通过 ${counts.passed} · 未通过 ${counts.failed} · 阻塞 ${counts.blocked}` : undefined;
  const metric = summary && counts?.total
    ? {completed:counts.passed + counts.failed, total:counts.total, unit:"条"} : undefined;
  return {stage, summary, metric, detail: t?.events.at(-1)?.text || "示例提测单"};
}
function stopLabel(t: TicketRow) {
  return t.queueOnly ? "取消排队" : "停止执行";
}
const preparationRefresh = ref(0);
let readingTickets = false;
watch(
  () => ready.value && listRoute.value === "tickets"
    && real.value.some(ticket => ticket.progress?.stage === "测试数据准备"),
  (active, _, cleanup) => {
    if (!active) return;
    const timer = window.setInterval(() => {
      if (!readingTickets && !document.hidden) preparationRefresh.value++;
    }, 3000);
    cleanup(() => clearInterval(timer));
  },
);
watch(
  [ready, listRoute, searchTerm, filter, pageNum, listRefresh, () => revisions.queue, () => revisions.list, preparationRefresh],
  async (inputs, previous, cleanup) => {
    const [ok, route] = inputs;
    let current = true;
    cleanup(() => {
      current = false;
    });
    if (!ok || !route) {
      readingTickets = false;
      loading.value = false;
      return;
    }
    const polling = inputs.slice(0, -1).every((value, index) => value === previous[index]);
    readingTickets = true;
    loading.value = !polling;
    const params = new URLSearchParams({
      page: String(pageNum.value),
      size: String(perPage.value),
    });
    if (searchTerm.value) params.set("q", searchTerm.value);
    if (route === "tickets") {
      params.set("include_progress", "true");
      if (canOpen("tickets")) params.set("include_drafts", "true");
    } else params.set("include_acceptance", "true");
    if (filter.value !== "all") params.set("status", filter.value);
    try {
      if (!polling && params.has("include_drafts")) {
        await migrateTicketDraft(submissionDraftKey.value).catch(() => {});
        if (!current) return;
      }
      const data = await api("tickets?" + params);
      if (current) {
        real.value = data.items;
        teamDrafts.value = data.drafts ?? [];
        total.value = data.total;
        pageNum.value = data.page;
        error.value = "";
      }
    } catch (e) {
      if (current) failed(e);
    } finally {
      if (current) {
        readingTickets = false;
        loading.value = false;
      }
    }
  },
);
function revisionsList() {
  return revisions.list;
}
watch(
  [ready, () => listRoute.value === "home", revisionsList, () => revisions.queue],
  async ([ok, home], _, cleanup) => {
    let current = true;
    cleanup(() => {
      current = false;
    });
    if (!ok || !home) return;
    try {
      const data = await api("dashboard");
      if (current) dashboard.value = data;
    } catch (e) {
      if (current) failed(e);
    }
  },
);
const detailRevision = computed(() => reviewingQuestions.value ? undefined :
  [revisions.ticket, revisions.runs, revisions.cases, revisions.questions, revisions.queue, revisions.catalog, changed.value].join("/"));
watch(
  [ready, selectedId, subscribedTicket, detailRevision, detailRefresh],
  async ([ok, id, subscribed], _, cleanup) => {
    let current = true;
    cleanup(() => {
      current = false;
    });
    if (!id) {
      detail.value = undefined;
      return;
    }
    if (!ok || subscribed !== id) return;
    try {
      const data = await api("tickets/" + id);
      if (current) {
        detail.value = data;
        error.value = "";
      }
    } catch (e) {
      if (current) failed(e);
    }
  },
);
watch(
  [
    ready,
    configKinds,
    () => revisions.catalog,
    () => (catalogKind.value === "projects" ? revisions.list : ""),
  ],
  async ([ok, kinds], _, cleanup) => {
    let current = true;
    cleanup(() => {
      current = false;
    });
    if (!ok || !kinds) return;
    catalogReady.value = kinds.split(",").every((k) => loadedKinds.has(k));
    const qs = new URLSearchParams();
    for (const k of kinds.split(",")) qs.append("kinds", k);
    if (catalogKind.value === "projects") qs.set("counts", "true");
    try {
      const { projectCounts: counts, ...data } = await api("catalog?" + qs);
      if (current) {
        teamCatalog.value = { ...teamCatalog.value, ...data };
        if (counts) projectCounts.value = counts;
        for (const k of kinds.split(",")) loadedKinds.add(k);
        catalogReady.value = true;
      }
    } catch (e) {
      if (current) failed(e);
    }
  },
);
watch(
  [
    ready,
    () =>
      page.value === "models" || page.value === "agents"
        ? "models"
        : page.value === "runner" || form.value
          ? "profiles"
          : "header",
    () => revisions.runner,
    () => revisions.catalog,
    runnerRefresh,
  ],
  async ([ok, mode], _, cleanup) => {
    runnerLoading.value = ok;
    if (!ok) return;
    const controller = new AbortController();
    cleanup(() => controller.abort());
    try {
      const data = await api(
        mode === "models" ? "runner?models=true" : mode === "profiles" ? "runner?profiles=true" : "runner",
        "GET", undefined, controller.signal,
      );
      if (!controller.signal.aborted) {
        runner.value = { ...runner.value, ...data };
        if (mode === "profiles") profilesLoaded.value = true;
        available.value = true;
      }
    } catch (e) {
      if (!controller.signal.aborted) {
        available.value = false;
        failed(e);
      }
    } finally {
      if (!controller.signal.aborted) runnerLoading.value = false;
    }
  },
);
function closePicker(e: PointerEvent) {
  if (!pickerEl.value?.contains(e.target as Node)) picker.value = false;
}
const menuTrigger = ref<HTMLButtonElement>();
const menuClose = ref<HTMLButtonElement>();
const narrowNavigation = window.matchMedia("(max-width: 760px)");
function syncNavigationWidth() {
  if (!narrowNavigation.matches) mobile.value = false;
}
watch(mobile, open => {
  if (narrowNavigation.matches) (open ? menuClose : menuTrigger).value?.focus();
}, { flush: "post" });
function closeMenus(e: KeyboardEvent) {
  if (e.key === "Escape") {
    picker.value = false;
    mobile.value = false;
  }
}
onMounted(() => {
  sync();
  loadSaved();
  window.addEventListener("hashchange", sync);
  window.addEventListener("storage", loadSaved);
  window.addEventListener(draftChangeEvent, refreshLocalDraft);
  document.addEventListener("pointerdown", closePicker);
  document.addEventListener("keydown", closeMenus);
  narrowNavigation.addEventListener("change", syncNavigationWidth);
});
onBeforeUnmount(() => {
  [tick, notifier].forEach(clearInterval);
  window.removeEventListener("hashchange", sync);
  window.removeEventListener("storage", loadSaved);
  window.removeEventListener(draftChangeEvent, refreshLocalDraft);
  document.removeEventListener("pointerdown", closePicker);
  document.removeEventListener("keydown", closeMenus);
  narrowNavigation.removeEventListener("change", syncNavigationWidth);
});
watch(
  [demo, reviewingQuestions],
  ([enabled, questions]) => {
    clearInterval(tick);
    time.value = Date.now();
    if (enabled && !questions)
      tick = window.setInterval(() => {
        time.value = Date.now();
      }, 1500);
  },
  { immediate: true },
);
watch(search, () => {
  if (demo.value) pageNum.value = 1;
});
const sampleTemplate = computed(() => seedTickets(anchor.value, demoCatalog.value).find(t =>
  t.productId && demoCatalog.value.projects.some(p => p.id === t.projectId && p.enabled) &&
  demoCatalog.value.products.some(p => p.id === t.productId && p.enabled) &&
  demoCatalog.value.environments.some(e => t.environmentIds?.includes(e.id) && e.enabled)));
function start(copy?: Ticket) {
  initial.value = copy
    ? (Object.fromEntries(
        Object.keys(blank).map((k) => [k, copy[k as keyof Fields]]),
      ) as Fields)
    : undefined;
  location.hash = `${space.value}/tickets/new`;
  sync();
}
async function refreshLocalDraft() {
  const key = submissionDraftKey.value;
  if (!demo.value) return;
  const saved = await readTicketDraft(key).catch(() => undefined);
  if (demo.value && key === submissionDraftKey.value) {
    localDraft.value = saved ? { ...draftRow(saved),
      project: demoCatalog.value.projects.find(p => p.id === saved.fields.projectId)?.name || saved.fields.project,
    } : undefined;
  }
}
watch([submissionDraftKey, page, form], () => { void refreshLocalDraft(); }, { immediate: true });
function draftHref(draft: DraftRow) {
  return `#${space.value}/tickets/new/draft${draft.id === "local" ? "" : "/" + draft.id}`;
}
async function removeDraft(draft: DraftRow) {
  if (!demo.value) return deleteServerDraft(draft);
  const removed = await clearTicketDraft(submissionDraftKey.value, String(draft.revision));
  if (!removed) throw new Error("草稿已变化，请刷新列表");
}
function rememberDraftUrl(id: string) {
  history.replaceState(null, "", "#team/tickets/new/draft/" + id);
}
function startVersionRegression(version:string) {
  const product=currentProduct.value, project=currentProject.value;
  if(!product||!project)return;
  initial.value={...blank,projectId:project.id,project:project.name,productId:product.id,product:product.name,version,suite:"regression",suiteIds:[],environmentIds:[],owner:demo.value?"体验用户":""};
  location.hash=`${space.value}/tickets/new`;
  sync();
}
function dismissMessage() {
  clearTimeout(notifier);
  toast.value = undefined;
}
function notify(text: string, type: "success" | "error" = "success") {
  clearTimeout(notifier);
  toast.value = { text, type };
  notifier = window.setTimeout(dismissMessage, type === "error" ? 5000 : 3200);
}
const retrying = ref(new Set<number>());
const manualTicket = ref<TicketRow | null>(null);
const selectionTicket = ref<TicketRow | null>(null);
const stopConfirmation = ref<TicketRow | null>(null);
const chatTicket = ref<TicketRow | null>(null);
const chatDemoTicket = computed(() => demo.value && chatTicket.value
  ? demoRecords.value.find(ticket => ticket.id === chatTicket.value?.id)
  : undefined);
watch([space, listRoute], () => {
  manualTicket.value = null;
  stopConfirmation.value = null;
  chatTicket.value = null;
});
const stopping = ref(new Set<number>());
function canStop(row: TicketRow) {
  return Boolean(row.stopTarget);
}
async function confirmStop() {
  const row = stopConfirmation.value;
  if (!row || !canStop(row) || stopping.value.has(row.id) || retrying.value.has(row.id)) return;
  stopping.value.add(row.id);
  try {
    if (demo.value) {
      const saved = demoData(), at = Date.now();
      time.value = at;
      const original = demoTicketsAt(saved.tickets, saved.anchor, saved.catalog, at).find(t => t.id === row.id);
      const current = original && demoTask(original, at);
      if (!current?.stopTarget || !original) {
        notify(formatId(row.id) + " 已无待停止的任务");
        return;
      }
      if (current.stopTarget !== row.stopTarget) throw Error("执行任务已变化，请刷新列表后再操作。");
      if (row.queueOnly && !current.queueOnly) throw Error("执行器已领取任务，请刷新列表后选择停止执行。");
      if (stopDemoReview(original, at)) {
        notify(formatId(row.id) + (row.queueOnly ? " 已取消示例评审排队" : " 已停止示例评审"));
        return;
      }
      const note = row.queueOnly ? "用户已取消本次排队。" : "用户已手动停止本次执行。";
      const pausedElapsed = original.continuedAt ? (original.pausedElapsed ?? 0) + at - original.continuedAt : at - (original.retryAt ?? original.created);
      const stopped: Ticket = { ...original, updated: at, simulation: false, status: "blocked", pausedElapsed,
        events: [...original.events, { at, text: note }], result: { note, files: [] } };
      persistDemo({ ...saved, tickets: [stopped, ...saved.tickets.filter(t => t.id !== row.id)] });
    } else {
      const {stopped} = await api("tickets/" + row.id + "/stop", "POST", {target: row.stopTarget, queuedOnly: row.queueOnly});
      if (!stopped) {
        notify(formatId(row.id) + " 已无待停止的任务");
        return;
      }
    }
    notify(formatId(row.id) + (stopLabel(row) === "取消排队" ? " 已取消排队" : " 当前任务已停止"));
  } catch (e) {
    notify((e as Error).message, "error");
  } finally {
    if (stopConfirmation.value === row) stopConfirmation.value = null;
    listRefresh.value++;
    stopping.value.delete(row.id);
  }
}
async function loadExecutionOptions(): Promise<ExecutionOptions> {
  const id = manualTicket.value!.id;
  if (!demo.value) return api("tickets/" + id + "/execution-options");
  const ticket = demoRecords.value.find(row => row.id === id);
  if (!ticket) throw Error("提测单不存在");
  return {...demoExecutionOptions(ticket),regression:demoRegressionOptions(ticket,demoCatalog.value)};
}
async function createRegression(input: RegressionInput) {
  const source = manualTicket.value!;
  let row: Ticket;
  if (demo.value) {
    const saved=demoData();
    const original=demoTicketsAt(saved.tickets,saved.anchor,saved.catalog,Date.now()).find(t=>t.id===source.id);
    if (!original) throw Error("示例来源单不存在");
    const prior=saved.tickets.find(t=>t.simulationKey===input.requestId);
    row=prior ?? demoRegression(original,saved.catalog,input,Math.max(200,...saved.tickets.map(t=>t.id))+1);
    if (!prior) persistDemo({...saved,tickets:[row,...saved.tickets]});
    time.value=Date.now();
  } else {
    row=(await api("tickets/"+source.id+"/regressions","POST",input)).ticket;
    real.value=[row,...real.value.filter(t=>t.id!==row.id)];
  }
  listRefresh.value++;
  go(space.value,"tickets",row.id);
  notify(formatId(row.id)+" 已创建，沿用 "+formatId(source.id)+" 的用例");
}
async function retryTicket(mode: ExecutionMode, target: string, requestId: string) {
  const t = manualTicket.value!;
  if (retrying.value.has(t.id)) throw Error("执行请求正在提交。");
  retrying.value.add(t.id);
  try {
    if (demo.value) {
      const original = demoRecords.value.find((row) => row.id === t.id);
      if (!original) throw Error("提测单不存在");
      if (mode === "retry-smoke") {
        const saved = demoData();
        const retried = retryDemoSmoke(original, target);
        persistDemo({ ...saved, tickets: [retried, ...saved.tickets.filter(item => item.id !== t.id)] });
        listRefresh.value++;
        notify(formatId(t.id) + " 已完成模拟冒烟补跑");
        return;
      }
      const option = demoExecutionOptions(original);
      if (option.active || option.target !== target) throw Error("最近批次已经变化，请刷新批次。");
      if (mode === "continue" && option.manualRegression) {
        const saved = demoData();
        persistDemo({ ...saved, tickets: [continueDemoRegression(original), ...saved.tickets.filter(item => item.id !== t.id)] });
        listRefresh.value++;
        notify(formatId(t.id) + " 已模拟完成完整回归");
        return;
      }
      if (mode === "continue" && resumeDemoBatch(original, target)) {
        time.value = Date.now();
        listRefresh.value++;
        notify(formatId(t.id) + " 已继续最近批次");
        return;
      }
      if (t.status !== "queued" || !original.simulation) {
        const saved = demoData(),
          stamp = Date.now();
        if (mode === "new") await archiveDemo(original);
        const retried = {
          ...original,
          status: "queued" as const,
          updated: stamp,
          simulation: true,
          qualityReview: true,
          resultSuite: mode === "new" ? undefined : original.resultSuite,
          retryAt: mode === "new" ? stamp : original.retryAt,
          continuedAt: mode === "continue" ? stamp : undefined,
          pausedElapsed: mode === "continue" ? original.pausedElapsed ?? Math.max(0, original.updated - (original.retryAt ?? original.created)) : undefined,
          events: mode === "new" ? original.events : [...original.events, {at: stamp, text: option.reviewBatch
            ? `第 ${primaryRef(original).slice(1)} 次提测继续执行 · 接续第 ${option.reviewBatch} 批` : "已继续本轮提测"}],
          result: undefined,
        };
        persistDemo({
          ...saved,
          tickets: [
            retried,
            ...saved.tickets.filter((item) => item.id !== t.id),
          ],
        });
      }
    } else {
      const { ticket } = await api("tickets/" + t.id + "/retry", "POST", {
        requestId, mode, target,
      });
      real.value = real.value.map((item) => (item.id === t.id ? ticket : item));
    }
    listRefresh.value++;
    const message = { "continue": "已继续最近批次", "new": "已开启新批次", "retry-smoke": "冒烟补跑已排队" };
    notify(`${formatId(t.id)} ${message[mode]}`);
  } finally {
    retrying.value.delete(t.id);
  }
}
async function submit(fields: Fields, uploads: Upload[], draft?: DraftSubmission) {
  let row: Ticket;
  if (demo.value) {
    const saved = demoData();
    const project = saved.catalog.projects.find(
      (p) => p.id === fields.projectId && p.enabled,
    );
    if (!project) throw new Error("所属项目已停用，请重新选择");
    const execution = executionFor(saved.catalog, fields.agentId);
    const files = uploads.map((u) => ({ ...u, id: createUuid() }));
    const attachments: Attachment[] = [
      ...(fields.attachments || []),
      ...files.map((u) => ({
        id: u.id,
        name: u.file.name,
        size: u.file.size,
        role: u.role,
      })),
    ];
    const apiAuth = fields.apiAuth
      ? { type: fields.apiAuth.type, header: fields.apiAuth.header }
      : undefined;
    row = newDemo(
      { ...fields, project: project.name, apiAuth, attachments },
      Math.max(200, ...saved.tickets.map((t) => t.id)) + 1,
      Date.now(),
    );
    row.suiteInputs = choices(seedLibrary(saved.catalog, fields.productId!), fields.suiteIds ?? []);
    checkDemoCaseTypes(row.kind, row.suiteInputs);
    row.product = saved.catalog.products.find(p=>p.id===fields.productId)?.name;
    row.testEnvironments = saved.catalog.environments.filter(e=>fields.environmentIds?.includes(e.id));
    row.execution = execution;
    row.databases = (project.databases || [])
      .filter((d) => d.enabled)
      .map(({ id, name, engine, database }) => ({
        id,
        name,
        engine,
        database,
      }));
    await storeBlobs(files);
    try {
      const latest = demoData();
      row.id = Math.max(200, ...latest.tickets.map((t) => t.id)) + 1;
      persistDemo({ ...latest, tickets: [row, ...latest.tickets] });
    } catch (e) {
      await storeBlobs(
        [],
        files.map((f) => f.id),
      );
      throw e;
    }
    time.value = Date.now();
  } else {
    row = (await api("tickets", "POST", ticketSubmission(submitKey, fields, uploads, draft))).ticket;
    real.value = [row, ...real.value.filter((t) => t.id !== row.id)];
  }
  form.value = false;
  search.value = "";
  filter.value = "all";
  pageNum.value = 1;
  go(space.value, "tickets", row.id);
  notify("提测单 " + formatId(row.id) + " 已提交");
}
async function saveEntry(
  kind: Kind,
  data: EntryInput,
  id?: number,
  logins?: EnvironmentLoginEdit,
): Promise<Entry> {
  if (demo.value) {
    const saved = demoData();
    if (kind === "projects" && id)
      data = {
        ...data,
        databases: saved.catalog.projects.find((p) => p.id === id)?.databases,
      };
    const row = saveDemoEntry(saved.catalog, kind, data, id, saved.lastProjectId);
    if (kind === "projects" && id)
      for (const ticket of saved.tickets) if (ticket.projectId === id) ticket.project = row.name;
    persistDemo(saved);
    return row;
  }
  let body: FormData | object = data;
  if (logins) {
    const submission = {environment:data, fields:{testLogins:logins.accounts}, revision:logins.revision, removed:logins.removed};
    body = submission;
    if (logins.sheet) {
      const formData = new FormData();
      formData.set("submission", JSON.stringify(submission));
      formData.set("accountSheet", logins.sheet);
      body = formData;
    }
  }
  const row = (await api(
    (logins ? "environments" : "catalog/" + kind) + (id ? "/" + id : ""),
    id ? "PUT" : "POST",
    body,
  )) as Entry;
  const list = teamCatalog.value[kind];
  if (kind === "projects" && id)
    row.databases = list.find((p) => p.id === id)?.databases;
  teamCatalog.value[kind] = list.some((r) => r.id === row.id)
    ? list.map((r) => (r.id === row.id ? row : r))
    : [...list, row];
  if (kind === "agents") Object.assign(teamCatalog.value, await api("catalog?kinds=agents"));
  return row;
}
async function uploadSkill(file: File, skillId?: number): Promise<WorkflowSkill> {
  if (demo.value) {
    const {prepareDemoSkill} = await import("./demoSkills");
    const packed = await prepareDemoSkill(file);
    const blobId = "skill-" + createUuid();
    const replacement = { pageDriver: packed.pageDriver, name: packed.name, version: packed.version, digest: packed.digest, blobId };
    await storeBlobs([{id: blobId, file: packed.file}]);
    try {
      const saved = demoData();
      const catalog = saved.catalog;
      const obsolete = syncDemoSkills(catalog, saved.tickets);
      const named = catalog.skills.find(s => s.name === packed.name);
      const previous = skillId === undefined ? named : catalog.skills.find(s => s.id === skillId);
      if (skillId !== undefined && !previous) throw new Error("找不到要更新的 Skill");
      if (previous?.builtin && previous.name !== packed.name) throw new Error("平台内置 Skill 的 name 需沿用原名称");
      if (named && named.id !== previous?.id) throw new Error("已有同名 Skill，请在该 Skill 的列表行更新，或填写其他 name");
      if (previous?.digest === packed.digest) {
        removeDemoSkillFiles([replacement]);
        return previous;
      }
      const skill = { ...replacement, id: previous?.id ?? (catalog.lastSkillId ?? 0) + 1, builtin: previous?.builtin ?? 0 };
      catalog.skills = [skill, ...catalog.skills.filter(s => s.id !== skill.id)];
      syncDemoSkills(catalog, saved.tickets);
      persistDemo(saved);
      removeDemoSkillFiles(previous ? [...obsolete, previous] : obsolete);
      return skill;
    } catch (e) {
      removeDemoSkillFiles([replacement]);
      throw e;
    }
  }
  const body = new FormData();
  body.set("file", file);
  const skill: WorkflowSkill = await (skillId === undefined ? api("skills", "POST", body) : api("skills/" + skillId, "PUT", body));
  teamCatalog.value.skills = [skill, ...teamCatalog.value.skills.filter(s => s.id !== skill.id)]
    .sort((a, b) => b.builtin - a.builtin || b.id - a.id);
  return skill;
}
async function verifyModel(id: number) {
  if (demo.value) {
    const saved = demoData();
    const model = saved.catalog.models.find(m => m.id === id);
    if (!model) throw new Error("模型已删除");
    model.verification = "示例验证完成（模拟）";
    model.verifiedAt = Date.now();
    persistDemo(saved);
  } else {
    const result = await api("models/" + id + "/verify", "POST");
    const model = teamCatalog.value.models.find(m => m.id === id);
    if (model) Object.assign(model, result);
  }
}
async function setDefault(id: number) {
  if (demo.value) {
    const saved = demoData();
    saved.catalog.agents.forEach(a => { a.isDefault = a.id === id; });
    persistDemo(saved);
    return;
  }
  await api("agents/" + id + "/default", "PUT");
  Object.assign(teamCatalog.value, await api("catalog?kinds=agents"));
}
async function deleteModel(id: number) {
  if (demo.value) {
    const saved = demoData();
    const job = demoRecords.value.find(t => t.execution?.modelId === id && (t.status === "queued" || t.status === "running"));
    if (job) throw new Error("不能删除。提测单 " + formatId(job.id) + " 有运行中或排队的任务。");
    const names = saved.catalog.agents.filter(a => a.enabled && a.modelId === id).map(a => a.name);
    if (names.length) throw new Error("不能删除。已启用的执行器「" + names.join("」「") + "」绑定了此模型。请先更换模型或停用执行器。");
    saved.catalog.models = saved.catalog.models.filter(m => m.id !== id);
    saved.catalog.lastDeletedModelId = Math.max(id, saved.catalog.lastDeletedModelId || 0);
    persistDemo(saved);
    return;
  }
  await api("catalog/models/" + id, "DELETE");
  teamCatalog.value.models = teamCatalog.value.models.filter(m => m.id !== id);
}
async function deleteProject(id: number) {
  if (demo.value) {
    const saved = demoData();
    const project = saved.catalog.projects.find((item) => item.id === id);
    if (!project) throw new Error("项目已不存在");
    const associated = [
      [demoRecords.value.some((ticket) => ticket.projectId === id), "提测单"],
      [saved.catalog.products.some((item) => item.projectId === id), "产品"],
      [Boolean(project.databases?.length), "数据库配置"],
    ] as const;
    const relation = associated.find(([exists]) => exists)?.[1];
    if (relation) throw new Error(`项目关联了${relation}，不能删除。可编辑项目并将状态改为停用。`);
    saved.catalog.projects = saved.catalog.projects.filter((item) => item.id !== id);
    saved.lastProjectId = Math.max(saved.lastProjectId, id);
    persistDemo(saved);
    return;
  }
  await api("catalog/projects/" + id, "DELETE");
  teamCatalog.value.projects = teamCatalog.value.projects.filter((item) => item.id !== id);
}
async function databaseAction(
  projectId: number,
  data: DatabaseInput,
  id?: number,
  test = false,
) {
  const saved = demo.value ? demoData() : undefined;
  const project = (saved?.catalog || teamCatalog.value).projects.find(
    (p) => p.id === projectId,
  );
  if (!project) throw new Error("项目已不存在");
  const rows = project.databases || [];
  let row: Database;
  if (saved) {
    if (test) throw new Error("请在团队工作区测试真实连接");
    if (
      rows.some(
        (r) => r.id !== id && r.name.toLowerCase() === data.name.toLowerCase(),
      )
    )
      throw new Error("已有同名连接");
    const { password, ...settings } = data;
    row = {
      ...settings,
      id: id ?? Math.max(0, ...rows.map((r) => r.id)) + 1,
      hasPassword: false,
    };
  } else {
    const endpoint = "projects/" + projectId + "/databases";
    if (test) {
      await api(
        endpoint + "/test" + (id ? "?entry_id=" + id : ""),
        "POST",
        data,
      );
      return;
    }
    row = await api(endpoint + (id ? "/" + id : ""), id ? "PUT" : "POST", data);
  }
  const current = (saved?.catalog || teamCatalog.value).projects.find(
    (p) => p.id === projectId,
  )!;
  const latest = current.databases || [];
  current.databases = latest.some((r) => r.id === row.id)
    ? latest.map((r) => (r.id === row.id ? row : r))
    : [...latest, row];
  if (saved) persistDemo(saved);
}
async function logout() {
  if (signingOut.value) return;
  signingOut.value = true;
  try {
    await api("auth/logout", "POST");
    emit("signedOut");
  } catch {
    notify("退出失败，请重试");
  } finally {
    signingOut.value = false;
  }
}
</script>
<template>
  <div class="app-shell">
    <button
      v-if="mobile"
      class="scrim"
      tabindex="-1"
      aria-label="收起导航"
      @click="mobile = false"
    />
    <aside id="workspace-navigation" class="sidebar" :class="{ open: mobile }">
      <div class="brand">
        <img src="/favicon.svg" width="36" height="36" alt="" />
        <div class="brand-text" aria-label="创联教育自动化测试平台">
          <b>创联教育</b><small>自动化测试平台</small>
        </div>
        <button
          class="icon-btn mobile-close"
          ref="menuClose"
          aria-label="关闭导航"
          @click="mobile = false"
        >
          <X :size="18" />
        </button>
      </div>
      <div v-if="workspaceNav.length" class="nav-section">
        <div class="nav-caption">工作空间</div>
        <button
          v-for="n in workspaceNav"
          :key="n.id"
          class="nav-link"
          :class="{ active: page === n.id }"
          :aria-current="page === n.id ? 'page' : undefined"
          @click="navigate(n.id)"
        >
          <component :is="n.icon" :size="18" />{{ n.name }}
          <span v-if="n.id === 'notifications' && unread" class="personal-unread" :aria-label="`${unread} 条未读`">{{ unread }}</span>
        </button>
      </div>
      <div v-if="managementNav.length" class="nav-section system-nav">
        <div class="nav-caption">平台管理</div>
        <button
          v-for="n in managementNav"
          :key="n.id"
          class="nav-link"
          :class="{ active: page === n.id }"
          :aria-current="page === n.id ? 'page' : undefined"
          @click="navigate(n.id)"
        >
          <component :is="n.icon" :size="18" />{{ n.name }}
        </button>
      </div>
      <div v-if="!demo && systemNav.length" class="nav-section system-nav">
        <div class="nav-caption">系统管理</div>
        <button v-for="n in systemNav" :key="n.id" class="nav-link"
          :class="{ active: page === n.id }" :aria-current="page === n.id ? 'page' : undefined" @click="navigate(n.id)">
          <component :is="n.icon" :size="18" />{{ n.name }}
        </button>
      </div>
      <div class="sidebar-bottom">
        <div v-if="isLocal" class="account-line">
          <button v-if="user?.role === 'submitter'" type="button" class="member-settings"
            aria-label="账号设置" title="账号设置" aria-haspopup="dialog" @click="accountSettings = true">
            <Settings :size="16" aria-hidden="true" />
            <span><strong>{{ user.displayName || user.username }}</strong><small>账号设置</small></span>
          </button>
          <span v-else><strong>{{ user?.username || 'admin' }}</strong> · 超级管理员</span>
          <button
            class="icon-btn"
            aria-label="退出登录"
            title="退出登录"
            :disabled="signingOut"
            @click="logout"
          >
            <LogOut :size="16" />
          </button>
        </div>
        <div v-if="user?.role !== 'submitter'" ref="pickerEl" class="space-wrap">
          <button
            class="workspace-picker"
            :aria-expanded="picker"
            @click="picker = !picker"
          >
            <span class="space-avatar"><Boxes :size="20" /></span
            ><span
              ><b>{{ demo ? "示例工作区" : "团队工作区" }}</b
              ><small>{{ demo ? "模拟测试数据" : "真实执行数据" }}</small></span
            ><ChevronsUpDown :size="15" />
          </button>
          <div v-if="picker" class="space-menu">
            <button
              v-for="s in ['demo', 'team'] as Space[]"
              :key="s"
              @click="switchSpace(s)"
            >
              <span
                ><b>{{ s === "demo" ? "示例工作区" : "团队工作区" }}</b
                ><small>{{
                  s === "demo" ? "体验提测与报告" : "提交真实测试任务"
                }}</small></span
              ><Check v-if="space === s" :size="16" />
            </button>
          </div>
        </div>
      </div>
    </aside>
    <div class="content-shell" :inert="mobile">
      <header class="topbar">
        <div class="crumb">
          <button
            class="icon-btn hamburger"
            ref="menuTrigger"
            aria-label="打开导航" aria-controls="workspace-navigation" :aria-expanded="mobile"
            @click="mobile = true"
          >
            <Menu :size="20" /></button
          ><Boxes class="crumb-icon" :size="17" /><span class="desktop-crumb"
            >工作空间</span
          ><span class="mobile-brand">创联教育自动化测试平台</span
          ><span class="slash">/</span
          ><b>{{ selectedId && !['case-list', 'defect-list'].includes(page) ? ticketSections[ticketSection] : nav.find((n) => n.id === page)?.name }}</b>
        </div>
        <div class="top-actions">
          <span class="date"><CalendarDays :size="15" />{{ day }}</span
          ><span v-if="canOpen('runner')" class="top-divider" /><button
            v-if="canOpen('runner')" class="top-status"
            :class="
              demo ? 'demo' : runner.online && available ? 'online' : 'offline'
            "
            @click="navigate('runner')"
          >
            <i />{{
              demo
                ? "演示模式"
                : !available ? "连接中"
                : runner.online ? "有执行器可接单" : "暂无可接单执行器"
            }}
          </button>
        </div>
      </header>
      <main :class="{ 'dashboard-page': page === 'home' && !form && !selectedId }">
        <div v-if="!hasMenus" class="panel empty">当前角色暂无可用菜单。</div>
        <template v-else>
        <nav v-if="projectSection" class="project-breadcrumb" aria-label="项目导航">
          <a :href="`#${space}/projects`">项目管理</a>
          <template v-if="currentProject">
            <ChevronRight :size="14" aria-hidden="true" />
            <a v-if="productId !== undefined" :href="productsHref(currentProject.id)">{{ currentProject.name }}</a>
            <span v-else aria-current="page">{{ currentProject.name }}</span>
          </template>
          <template v-if="currentProduct">
            <ChevronRight :size="14" aria-hidden="true" />
            <span aria-current="page">{{ currentProduct.name }}</span>
          </template>
        </nav>
        <div v-if="!selectedId && !form && page !== 'accounts' && page !== 'case-list' && page !== 'defect-list' && (demoPersonal || !personalMenus.includes(page))" class="page-head" :class="{ 'demo-personal-head': demoPersonal }">
          <div>
            <h1>{{ title }}</h1>
            <p>
              {{
                page === "home"
                  ? "跟踪研发提测、自动化执行与测试结果。"
                  : page === "tickets"
                    ? "查看提测单的当前状态和本轮执行结果。"
                    : demoPersonal ? "按示例提测人查看本人提交的记录。"
                    : catalogKind === "projects"
                        ? "点击项目进入产品管理。"
                        : libraryPage ? "维护所属产品的用例版本，为后续提测和缺陷复测选择回归范围。"
                        : datasetsPage ? "登记可跨提测单使用的只读样本及其定位条件。"
                        : versionsPage ? "维护当前产品的版本，查看各版本关联的提测单。"
                        : catalogKind === "products" ? "维护当前项目的产品，配置测试端环境或查看版本。"
                        : catalogKind === "environments" ? "维护当前产品的终端入口、登录账号和设备条件。"
                        : page === "models"
                          ? "维护执行器使用的模型和连接凭据。"
                          : page === "agents"
                            ? "维护 Agent、模型与 Skill 组合，选择新提测单的默认执行器。"
                            : page === "roles" ? "为角色配置可访问菜单。" : page === "runner" ? "查看已维护的执行器能否接单。" : "查看各阶段 Token、耗时与预算使用情况。"
              }}
            </p>
          </div>
          <label v-if="demoPersonal" class="filter demo-owner">示例提测人
            <select v-model="demoOwner" aria-label="示例提测人">
              <option v-for="name in demoOwners" :key="name">{{ name }}</option>
            </select>
            <ChevronDown :size="14" aria-hidden="true" />
          </label>
          <div v-if="canOpen('tickets') && (page === 'home' || page === 'tickets') && !form && !selected" class="ticket-actions">
            <button v-if="demo && page === 'home' && sampleTemplate" class="btn" @click="start(sampleTemplate)">用示例数据开始</button>
          <button
            class="btn primary"
            :disabled="teamUnavailable"
            @click="start()"
          >
            <Plus :size="17" />新建提测
          </button>
          </div>
        </div>
        <div v-if="!demo && (!isLocal || error)" class="notice">
          <span>{{
            isLocal ? error : "团队项目、配置与执行记录保存在本机 Python 服务。"
          }}</span>
          <a
            v-if="!isLocal"
            href="http://127.0.0.1:5186/#team/home"
            target="_blank"
            rel="noreferrer"
            >打开本机团队平台</a
          >
        </div>
        <template v-if="!form && !selectedId && page !== 'case-list' && page !== 'defect-list'">
        <Trend
          v-if="page === 'home'"
          :records="trendRecords"
          :dashboard="demo ? undefined : dashboard"
          :time="time"
          @filter="(k) => navigate('tickets', k)"
        />
        <ProductLibrary v-if="libraryPage && currentProduct && (demo || catalogReady) && !teamUnavailable"
          :key="space+'-'+currentProduct.id" :space="space" :catalog="catalog" :product="currentProduct" :revision="revisions.library"
          :script-admin="demo || user?.role === 'superadmin'" />
        <ProductDatasets
          v-else-if="datasetsPage && currentProduct && (demo || catalogReady) && !teamUnavailable"
          :key="space+'-'+currentProduct.id" :space="space" :product="currentProduct"
          :environments="catalog.environments.filter(env => env.productId === currentProduct?.id)" :admin="demo || user?.role === 'superadmin'"
        />
        <ProductVersions
          v-else-if="versionsPage && currentProduct && (demo || catalogReady) && !teamUnavailable"
          :key="JSON.stringify([space, currentProduct.id, selectedVersion])"
          :product-id="currentProduct.id"
          :catalog="catalog"
          @regression="startVersionRegression"
          :version="selectedVersion"
          :href="versionsHref(currentProduct)"
          :space="space"
          :demo-tickets="demo ? demoRecords : undefined"
          :demo-versions="currentProduct.versions"
          :save-demo-version="saveDemoVersion"
          :revision="[revisions.list, revisions.versions].join('/')"
        />
        <CatalogPage
          v-else-if="catalogKind && !libraryPage && !versionsPage && !datasetsPage && (demo || catalogReady) && !teamUnavailable && (!projectSection || catalogParent)"
          :key="`${space}-${catalogKind}-${projectId}-${productId}`"
          :kind="catalogKind"
          :parent="catalogParent"
          :child-href="catalogChildHref"
          :versions-href="versionsHref"
          :demo="demo"
          :database-action="databaseAction"
          :delete-project="deleteProject"
          :delete-model="deleteModel"
          :verify-model="verifyModel"
          :catalog="catalog"
          :model-options="workspaceCapabilities.modelOptions"
          :local-services="workspaceCapabilities.localServices"
          :agent-options="workspaceCapabilities.agentOptions"
          :upload-skill="uploadSkill"
          :set-default="setDefault"
          :tickets="demo ? demoRecords : []"
          :project-counts="demo ? undefined : projectCounts"
          :save="saveEntry"
          @saved="notify" @refreshed="runnerRefresh++"
        />
        <div v-else-if="projectSection && (demo || catalogReady) && !teamUnavailable" class="panel empty">
          <h3>{{ productId === undefined ? "未找到该项目" : "当前项目下未找到该产品" }}</h3>
          <a class="btn" :href="currentProject ? productsHref(currentProject.id) : `#${space}/projects`">
            {{ currentProject ? "返回产品列表" : "返回项目列表" }}
          </a>
        </div>
        <div v-else-if="catalogKind && isLocal && !error" class="panel empty" role="status">
          正在读取配置…
        </div>
        <SubmitterAccounts v-else-if="page === 'accounts'" :key="space" :space="space" />
        <RoleManagement v-else-if="page === 'roles' && !demo" :user="user" />
        <UsageDashboard v-else-if="page === 'usage' && !demo" />
        <SubmitterWorkspace v-else-if="!demo && user && personalMenus.includes(page)" :user="user" @unread="unread = $event" />
        <ExecutorStatusPanel v-else-if="page === 'runner'" :profiles="statusProfiles" :demo="demo"
          :connected="available" :loaded="demo || profilesLoaded" :loading="runnerLoading"
          :checked="runner.checkedAt ? formatTicketTime(runner.checkedAt) : ''" @refresh="runnerRefresh++" />
        <TicketList v-else-if="!catalogKind" v-model:search="search" v-model:filter="filter"
          :rows="visible" :total="recordCount" :page="cur" :pages="pages" :loading="loading"
          :drafts="visibleDrafts" :draft-href="draftHref" :remove-draft="removeDraft"
          :recent="page === 'home'" :list-href="demoPersonal ? '#demo/my-tickets' : canOpen('tickets') ? `#${space}/tickets` : undefined"
          :create-disabled="teamUnavailable" :snapshot="demo ? demoStageFor : undefined"
          @refresh="listRefresh++" @create="start()" @page-change="pageNum = $event">
          <template #heading>
            <div v-if="page === 'home'" class="panel-heading">
              <div class="panel-title">
                <span class="panel-icon"><ClipboardList :size="18" /></span>
                <h2>近期提测</h2>
              </div>
              <button v-if="canOpen('tickets')" class="text-btn" @click="navigate('tickets')">查看全部<ChevronRight :size="15" /></button>
            </div>
          </template>
          <template #actions="{ ticket }">
            <template v-if="demoPersonal">
              <a class="text-btn" :href="`#demo/my-tickets/${ticket.id}`" @click.stop>查看详情</a>
              <a class="text-btn" :href="`#demo/my-tickets/${ticket.id}/questions`" @click.stop>需求答疑</a>
            </template>
            <button type="button" class="text-btn" aria-haspopup="dialog"
              :aria-label="'唤起小测 ' + ticket.title" @click.stop="chatTicket = ticket">唤起小测</button>
            <a v-if="ticket.reviewPreflightState && ticket.reviewPreflightState !== 'checking'" class="text-btn"
              :href="`#${space}/${demoPersonal ? 'my-tickets' : 'tickets'}/${ticket.id}`" @click.stop>{{ ticket.reviewPreflightState === 'awaiting_start' ? '开始测试' : '查看执行前检查' }}</a>
            <button v-if="ticket.reviewPreflightState === 'awaiting_start'" type="button" class="text-btn"
              :aria-label="'按提测清单选测 ' + ticket.title" @click.stop="selectionTicket = ticket">清单选测</button>
            <button v-if="!demoPersonal && !canStop(ticket) && ((!ticket.reviewPreflightState && ticket.status !== 'running' && ticket.status !== 'queued') || ticket.resumable)"
              class="text-btn" :disabled="retrying.has(ticket.id) || stopping.has(ticket.id) || loading"
              :aria-label="'手动执行 ' + ticket.title" @click.stop="manualTicket = ticket">手动执行</button>
            <button v-if="!demoPersonal && canStop(ticket)" class="text-btn danger"
              :disabled="stopping.has(ticket.id) || retrying.has(ticket.id) || loading"
              :aria-label="stopLabel(ticket) + ' ' + ticket.title" @click.stop="stopConfirmation = { ...ticket }">{{ stopLabel(ticket) }}</button>
          </template>
        </TicketList>
        </template>
        <StandaloneTicketPage v-if="!form && (page === 'case-list' || page === 'defect-list')"
          :kind="page" :space="space" :catalog="catalog" :revisions="revisions" :selected-id="selectedId"
          :ticket="selected" :demo-tickets="demo ? demoRecords : undefined" @select="selectStandaloneTicket" />
        <TicketDetails v-if="selected && !form && page !== 'case-list' && page !== 'defect-list'" :key="space+'-'+page+'-'+selected.id" :ticket="selected" :catalog="catalog" :revisions="revisions" :space="space" :section="ticketSection" :report-ref="reportRef"
          :execution-chat-allowed="demo || user?.role === 'superadmin'"
          :personal="demoPersonal ? { listHref: '#demo/my-tickets', backLabel: '我的提测', ticketHref: '#demo/my-tickets/' + selected.id, questionsOnly: false, fromInbox: false } : undefined"
          @repeat="start(selected)" @refresh-ticket="refreshTicketDetail" @repository-saved="repositorySaved"
          @start-demo="startDemoTicketTesting(selected)" @select-delivery="selectionTicket = selected"
          @append-demo-environments="appendDemoEnvironments" />
        <TicketForm v-if="form && (demo || catalogReady)" :key="submissionDraftKey + '/' + resumeDraft + '/' + selectedDraftId"
          :space="space" :initial="initial" :draft-key="submissionDraftKey" :resume-draft="resumeDraft" :draft-id="selectedDraftId"
          :catalog="catalog" :runner-profiles="demo ? undefined : runner.profiles" :agent-options="workspaceCapabilities.agentOptions"
          :upload-skill="uploadSkill" :can-manage-projects="demo || canOpen('projects')" :save-entry="saveEntry" :save="submit"
          @draft-saved="rememberDraftUrl" @validation-error="notify($event, 'error')" @close="go(space, 'tickets')" />
        </template>
      </main>
    </div>

    <AccountSettings v-if="accountSettings && user?.role === 'submitter'" :user="user"
      @close="accountSettings = false" @profile-updated="emit('profileUpdated', $event)"
      @password-changed="emit('passwordChanged')" />
    <TicketChatDrawer v-if="chatTicket" :key="space + '/chat/' + chatTicket.id"
      :space="space" :ticket="chatTicket" :demo-ticket="chatDemoTicket"
      :execution-allowed="demo || user?.role === 'superadmin'" @close="chatTicket = null" />
    <Modal v-if="stopConfirmation" :title="stopLabel(stopConfirmation) + '？'"
      aria-describedby="stop-ticket-name stop-effect" @close="!stopping.has(stopConfirmation.id) && (stopConfirmation = null)">
      <div class="modal-body">
        <p id="stop-ticket-name"><strong>{{ formatId(stopConfirmation.id) }} · {{ stopConfirmation.title }}</strong></p>
        <p id="stop-effect">{{ stopConfirmation.queueOnly
          ? '确认后，这张提测单当前排队的任务将移出队列。'
          : '确认后，将停止这张提测单当前的执行任务，并取消本单仍在排队的任务。' }}</p>
      </div>
      <footer class="modal-foot">
        <button type="button" class="btn" autofocus :disabled="stopping.has(stopConfirmation.id)" @click="stopConfirmation = null">
          {{ stopConfirmation.queueOnly ? '保留排队' : '继续执行' }}
        </button>
        <button type="button" class="btn danger" :disabled="stopping.has(stopConfirmation.id)" @click="confirmStop">
          {{ stopping.has(stopConfirmation.id) ? '提交中…' : '确认' + stopLabel(stopConfirmation) }}
        </button>
      </footer>
    </Modal>
    <DeliverySelectionModal v-if="selectionTicket" :key="space + selectionTicket.id" :ticket-id="selectionTicket.id"
      :space="space" :demo-ticket="selectionDemoTicket" @close="selectionTicket = null" @executed="deliverySelectionExecuted" />
    <ManualExecution v-if="manualTicket" :key="space + manualTicket.id" :ticket="manualTicket" :space="space" :load="loadExecutionOptions"
      :regress="createRegression" :execute="retryTicket" @close="manualTicket = null" />
    <div v-if="toast" class="toast" :class="{ 'toast-error': toast.type === 'error' }"
      :role="toast.type === 'error' ? 'alert' : 'status'">
      <component :is="toast.type === 'error' ? CircleAlert : Check" :size="18" aria-hidden="true" />
      <span>{{ toast.text }}</span>
      <button v-if="toast.type === 'error'" type="button" class="icon-btn" aria-label="关闭提示" @click="dismissMessage">
        <X :size="16" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>
