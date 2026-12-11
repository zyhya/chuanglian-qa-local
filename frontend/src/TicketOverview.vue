<script setup lang="ts">
import { ref } from "vue";
import {
  ExternalLink,
  FileText,
  GitBranch,
  ChevronRight,
  ClipboardCheck,
} from "lucide-vue-next";
import { api } from "./api";
import { formatId, states, suites, testTypes, type Space, type Ticket } from "./tickets";
import {
  authNames,
  downloadDemo,
  fileSize,
  type Attachment,
} from "./materials";
const props = defineProps<{ ticket: Ticket; space: Space; personal?: boolean }>();
const impactText = ref(""),
  impactError = ref("");
async function showImpact() {
  try {
    impactText.value = (
      await api(`tickets/${props.ticket.id}/impact-analysis?preview=true`)
    ).content;
    impactError.value = "";
  } catch (e) {
    impactError.value = (e as Error).message;
  }
}
const attachmentError = ref("");
async function openDemoFile(a: Attachment) {
  try {
    await downloadDemo(a);
    attachmentError.value = "";
  } catch (e) {
    attachmentError.value = (e as Error).message;
  }
}
</script>
<template>
  <div class="ticket-overview">
    <div class="ticket-stack">
      <section v-if="ticket.sourceTicketId" class="ticket-card">
        <h2>用例回归</h2>
        <p>已沿用原单的需求和用例评审。
          <a v-if="!personal" class="text-btn" :href="'#'+space+'/tickets/'+ticket.sourceTicketId">来源 {{formatId(ticket.sourceTicketId)}}</a>
        </p>
        <p v-if="ticket.regression" class="muted">共 {{ticket.regression.total}} 条，冒烟 {{ticket.regression.smoke}} 条，剩余自动回归 {{ticket.regression.total-ticket.regression.manual-ticket.regression.smoke}} 条，人工 {{ticket.regression.manual}} 条。</p>
      </section>
      <section v-if="ticket.relatedRegressions?.length && !personal" class="ticket-card">
        <h2>关联回归记录</h2>
        <div class="link-line" v-for="item in ticket.relatedRegressions" :key="item.id">
          <a class="text-btn" :href="'#'+space+'/tickets/'+item.id">{{formatId(item.id)}} · {{item.version}}</a>
          <span>{{states[item.status]}}</span>
          <a class="text-btn" :href="'#'+space+'/tickets/'+item.id+'/report'">查看报告</a>
        </div>
      </section>
      <section class="ticket-card">
        <h2><ClipboardCheck :size="19" />变更及验收要点</h2>
        <p class="scope-copy">{{ ticket.scope }}</p>
        <div
          v-if="
            ticket.regressionScope || (!ticket.sourceTicketId && ticket.productId && space === 'team' && !personal)
          "
          class="impact-block"
        >
          <h3>关联回归</h3>
          <p v-if="ticket.regressionScope">{{ ticket.regressionScope }}</p>
          <button
            v-if="ticket.productId && space === 'team' && !personal"
            class="text-btn"
            @click="showImpact"
          >
            查看影响分析
          </button>
          <a
            v-if="impactText"
            class="text-btn"
            :href="'/api/tickets/' + ticket.id + '/impact-analysis'"
            download
            >下载清单</a
          >
          <pre v-if="impactText" class="prewrap">{{ impactText }}</pre>
          <p v-if="impactError" role="status" class="muted">
            {{ impactError }}
          </p>
        </div>
      </section>
      <section class="ticket-card">
        <h2><FileText :size="19" />提测资料</h2>
        <div v-if="ticket.gitRepo" class="link-line">
          <GitBranch :size="15" /><span>Git 仓库</span>
          <a
            v-if="/^https?:\/\//i.test(ticket.gitRepo)"
            :href="ticket.gitRepo"
            target="_blank"
            rel="noreferrer"
            >{{ ticket.gitRepo }}</a
          ><code v-else>{{ ticket.gitRepo }}</code>
        </div>
        <div v-if="ticket.gitRepo" class="link-line"><GitBranch :size="15" /><span>被测代码</span><code>{{ticket.gitRef || "默认分支"}}</code></div>
        <div
          v-if="ticket.prototypeUrl || ticket.requirements"
          class="link-line"
        >
          <ExternalLink :size="15" /><a
            :href="ticket.prototypeUrl || ticket.requirements"
            target="_blank"
            rel="noreferrer"
            >{{ ticket.prototypeUrl ? "查看原型" : "查看原需求链接" }}</a
          >
        </div>
        <div v-if="ticket.apiDocUrl" class="link-line">
          <ExternalLink :size="15" /><a
            :href="ticket.apiDocUrl"
            target="_blank"
            rel="noreferrer"
            >查看接口文档</a
          >
        </div>
        <p v-if="ticket.apiAuth" class="field-help">
          接口鉴权 · {{ authNames[ticket.apiAuth.type]
          }}{{
            ticket.apiAuth.header ? "（" + ticket.apiAuth.header + "）" : ""
          }}
        </p>
        <div v-for="a in ticket.attachments" :key="a.id" class="material-row">
          <FileText :size="16" /><span
            >{{ a.role === "api" ? "接口文档" : "需求附件" }} · {{ a.name
            }}<small>{{ fileSize(a.size) }}</small></span
          >
          <a
            v-if="space === 'team'"
            class="text-btn"
            :href="'/api/tickets/' + ticket.id + '/attachments/' + a.id"
            :download="a.name"
            >下载</a
          ><button v-else class="text-btn" @click="openDemoFile(a)">
            下载
          </button>
        </div>
        <p v-if="attachmentError" class="error" role="alert">
          {{ attachmentError }}
        </p>

        <p
          class="muted"
          v-if="
            !(
              ticket.gitRepo ||
              ticket.apiDocUrl ||
              ticket.apiAuth ||
              ticket.requirements ||
              ticket.prototypeUrl ||
              ticket.attachments?.length
            )
          "
        >
          本单未附提测资料。
        </p>
      </section>
    </div>
    <aside class="ticket-card summary-card">
      <h2>提测信息</h2>
      <dl class="ticket-facts">
        <dt>所属项目</dt>
        <dd>{{ ticket.project }}</dd>
        <template v-if="ticket.product"
          ><dt>产品</dt>
          <dd>{{ ticket.product }}</dd></template
        >
        <dt>提测版本</dt>
        <dd>{{ ticket.version }}</dd>
        <dt>提测人</dt>
        <dd>{{ ticket.owner }}</dd>
        <template v-if="ticket.designScope">
          <dt>用例设计范围</dt>
          <dd>全量用例</dd>
        </template>
        <dt>测试执行范围</dt>
        <dd>{{ suites[ticket.suite] }}</dd>
        <template v-if="ticket.designScope && ticket.suite === 'smoke'">
          <dt>剩余用例设计</dt>
          <dd>{{ ticket.designSupplementStatus === "passed" ? "已完成全量设计和评审"
            : ticket.designSupplementStatus === "running" ? "补充及评审中"
            : ticket.designSupplementStatus === "queued" ? "等待补充"
            : ticket.designSupplementStatus === "blocked" ? "补充未完成，可继续最近批次"
            : "冒烟批次结束后开始" }}</dd>
        </template>
        <dt>测试类型</dt>
        <dd>{{ ticket.kind === "mixed" ? "页面 + 接口（历史）" : testTypes[ticket.kind] }}</dd>
        <template v-if="ticket.kind === 'stress' && ticket.stress">
          <dt>并发数</dt><dd>{{ ticket.stress.concurrency }}</dd>
          <dt>每场景请求数</dt><dd>{{ ticket.stress.requests }} 次</dd>
        </template>
        <dt>提交时间</dt>
        <dd>
          {{
            new Date(ticket.created).toLocaleString("zh-CN", {
              timeZone: "Asia/Shanghai",
              hour12: false,
            })
          }}
        </dd>
      </dl>
      <a
        class="terminal-summary"
        :href="`#${space}/tickets/${ticket.id}/environment`"
        ><span
          >提测终端<strong>{{
            ticket.testEnvironments?.map((e) => e.name).join("、") ||
            "查看测试地址"
          }}</strong></span
        ><ChevronRight :size="16"
      /></a>
    </aside>
  </div>
</template>
