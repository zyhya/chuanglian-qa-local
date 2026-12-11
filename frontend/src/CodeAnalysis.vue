<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { GitBranch } from "lucide-vue-next";
import { api } from "./api";
import { gitAddress } from "./materials";
import type { Issue } from "./quality";
import type { RepositoryUpdate, Ticket, Space } from "./tickets";

type Result = {
  actor: string;
  at: number;
  requested: string;
  revision: number;
  defaultBranch: boolean;
  branch: string;
  commit: string;
  overview?: string;
  summary: string;
  locations: { path: string; line: number; reason: string }[];
  solution: string;
  checks: string;
  files: number;
};
const p = defineProps<{
  issue: Issue;
  ticket: Ticket;
  space: Space;
  readonly?: boolean;
}>();
const emit = defineEmits<{ repositorySaved: [update: RepositoryUpdate] }>();
const selection = ref(p.ticket.gitRef || ""),
  repositoryInput = ref(""),
  savedRepository = ref(""),
  skipped = ref(false),
  savedNotice = ref(false),
  busy = ref(false),
  error = ref(""),
  records = ref<Result[]>([]);
const ticketId = p.ticket.id;
const ticketEndpoint = "tickets/" + ticketId;
const endpoint = ticketEndpoint + "/issues/" + p.issue.id + "/analyses";
const key =
  "chuanglian.qa.demo.defect-analysis." + p.ticket.id + "." + p.issue.id;
const matching = computed(() =>
  records.value.find(
    (r) =>
      r.requested === selection.value.trim() && r.revision === p.issue.revision,
  ),
);
const display = computed(() =>
  p.readonly ? records.value : matching.value ? [matching.value] : [],
);
const repository = computed(() => p.ticket.gitRepo || savedRepository.value);
watch(() => p.ticket.gitRepo, (value, previous) => {
  if (value && !previous && !savedRepository.value && !busy.value) {
    selection.value = p.ticket.gitRef || "";
  }
});
function saved(gitRepo: string, gitRef: string) {
  savedRepository.value = gitRepo;
  savedNotice.value = true;
  selection.value = gitRef;
  emit("repositorySaved", { ticketId, gitRepo, gitRef });
}
function skip() {
  skipped.value = true;
  error.value = "";
}
async function analyze() {
  if (busy.value || p.readonly || skipped.value) return;
  busy.value = true;
  error.value = "";
  let supplied = "";
  try {
    const requested = selection.value.trim();
    if (!repository.value) {
      supplied = gitAddress(repositoryInput.value.trim());
      if (!supplied) throw new Error("请填写 Git 仓库地址");
    }
    let result: Result;
    if (p.space === "team") {
      result = await api(endpoint, "POST", {
        ...(supplied ? { gitRepo: supplied } : {}),
        gitRef: requested,
        revision: p.issue.revision,
      });
    } else {
      result = {
        actor: "admin",
        at: Date.now(),
        requested,
        revision: p.issue.revision,
        defaultBranch: !requested,
        branch: requested || "示例默认分支",
        commit: "示例，未访问实际仓库",
        files: 0,
        locations: [],
        overview: "示例工作区演示从复现步骤追踪写入及回查逻辑。",
        summary: "示例工作区仅演示分析流程，未读取真实代码。",
        solution: "核对复现步骤涉及的写入与回查逻辑，确认边界条件。",
        checks: "用原失败用例验证，并检查相邻场景。",
      };
    }
    if (supplied) saved(supplied, requested);
    records.value = [result, ...records.value].slice(0, 10);
    if (p.space === "demo")
      localStorage.setItem(key, JSON.stringify(records.value));
  } catch (e) {
    error.value = (e as Error).message;
    if (supplied && p.space === "team") {
      // A validated repository can be saved even if the model call fails.
      const current: Ticket | undefined = await api(ticketEndpoint).catch(() => undefined);
      if (current?.gitRepo) saved(current.gitRepo, current.gitRef || "");
    }
  } finally {
    busy.value = false;
  }
}
onMounted(async () => {
  if (!p.readonly && !repository.value) return;
  try {
    records.value =
      p.space === "team"
        ? await api(endpoint)
        : JSON.parse(localStorage.getItem(key) || "[]");
    if (!p.readonly && !matching.value) await analyze();
  } catch (e) {
    error.value = (e as Error).message;
  }
});
</script>
<template>
  <section v-if="!skipped && (!readonly || records.length || error)" class="code-analysis">
    <h4><GitBranch :size="16" />只读代码分析</h4>
    <template v-if="!readonly">
      <p v-if="repository">{{ repository }}</p>
      <small v-if="savedNotice" role="status">Git 信息已保存到提测单</small>
      <template v-if="!repository">
        <p>这张提测单还没有 Git 地址。补填后可读取相关代码并给出修改建议。</p>
        <label class="field">
          Git 仓库地址
          <input v-model.trim="repositoryInput" maxlength="2000" :disabled="busy"
            placeholder="填写执行器可读取的 HTTPS 或 SSH 地址" @keydown.enter.prevent="analyze" />
        </label>
      </template>
      <label class="field"
        >分析分支或提交号
        <input
          v-model.trim="selection"
          maxlength="200"
          :disabled="busy"
          placeholder="留空使用默认分支"
          @keydown.enter.prevent="analyze"
        />
      </label>
      <div class="analysis-tools">
        <span>{{ selection ? "指定版本" : "使用默认分支" }} · 仅提供建议</span>
        <div class="analysis-actions">
          <button v-if="!repository" type="button" class="btn small" :disabled="busy" @click="skip">
            跳过，直接登记修复
          </button>
          <button type="button" class="btn small" :class="{ primary: !repository }" :disabled="busy" @click="analyze">
            {{ busy ? "正在分析…" : !repository ? "补填并分析" : matching ? "重新分析" : "分析代码" }}
          </button>
        </div>
      </div>
      <small v-if="busy" role="status"
        >正在读取代码，仍可直接登记已完成的修复。</small
      >
    </template>
    <p v-if="error" class="error" role="alert">
      {{ error }} {{ readonly ? "" : "可直接填写下方修复说明。" }}
    </p>
    <details v-for="(result, index) in display" :key="result.at" :open="!index">
      <summary>
        {{
          result.defaultBranch
            ? "默认分支 " + (result.branch || "HEAD")
            : result.requested
        }}
        · {{ new Date(result.at).toLocaleString("zh-CN") }}
      </summary>
      <small>{{ result.actor }} · {{ result.commit }}</small>
      <p v-if="result.files">
        分析范围为 {{ result.files }} 个文件的相关片段，以下结论需研发核实。
      </p>
      <template v-if="result.overview">
        <strong>相关代码逻辑</strong>
        <p>{{ result.overview }}</p>
      </template>
      <strong>疑似缺陷位置与依据</strong>
      <p>{{ result.summary }}</p>
      <template v-if="result.locations.length">
        <p v-for="(loc, n) in result.locations" :key="n">
          <code>{{ loc.path }}:{{ loc.line }}</code
          ><br />{{ loc.reason }}
        </p>
      </template>
      <strong>代码修改建议</strong>
      <p>{{ result.solution }}</p>
      <strong>验证方法</strong>
      <p>{{ result.checks }}</p>
    </details>
  </section>
</template>
<style scoped>
.code-analysis {
  background: var(--ground);
  border: 1px solid var(--line);
  border-radius: 9px;
  padding: 14px;
  font-size: 13px;
  overflow-wrap: anywhere;
  line-height: 1.65;
}
.code-analysis :is(h4, .analysis-tools) {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  margin: 0;
}
.code-analysis h4 {
  font-size: 15px;
}
.analysis-tools {
  justify-content: space-between;
  color: var(--secondary);
  margin-top: 8px !important;
}
.analysis-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.code-analysis p {
  white-space: pre-wrap;
  margin: 5px 0 10px;
}
.code-analysis details {
  border-top: 1px solid var(--line);
  margin-top: 10px;
  padding-top: 10px;
}
.code-analysis summary {
  cursor: pointer;
  color: var(--accent);
}
.code-analysis strong {
  display: block;
  margin-top: 8px;
}
.code-analysis small {
  color: var(--secondary);
  display: block;
  overflow-wrap: anywhere;
}
</style>
