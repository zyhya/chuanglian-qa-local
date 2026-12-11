<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from "vue";
import { Eye, EyeOff, LockKeyhole, UserRound } from "lucide-vue-next";
import App from "./App.vue";
import { api, hostedPreview } from "./api";
import type { User } from "./access";

const state = ref<"checking" | "signedIn" | "guest" | "offline">(
  hostedPreview ? "signedIn" : "checking",
);
const user = ref<User>();

const username = ref(""),
  password = ref(""),
  visible = ref(false);
const busy = ref(false),
  error = ref("");
const notice = ref("");
async function check() {
  state.value = "checking";
  try {
    const session = await api("auth/session");
    user.value = session.user ?? undefined;
    state.value = user.value ? "signedIn" : "guest";
    error.value = "";
  } catch {
    state.value = "offline";
    error.value = "请确认平台的 Python 服务已启动。";
  }
}
function guest() {
  state.value = "guest";
  user.value = undefined;
  password.value = "";
  visible.value = false;
  error.value = "";
  notice.value = "";
}
function profileUpdated(displayName: string) {
  if (user.value) user.value = { ...user.value, displayName };
}
function passwordChanged() {
  username.value = user.value?.username || username.value;
  guest();
  notice.value = "密码已修改，请使用新密码登录。";
}
async function login() {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    const session = await api("auth/login", "POST", {
      username: username.value,
      password: password.value,
    });
    user.value = session.user;
    password.value = "";
    visible.value = false;
    state.value = "signedIn";
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
onMounted(() => {
  if (!hostedPreview) void check();
  window.addEventListener("qa-session-ended", guest);
  window.addEventListener("pageshow", restored);
});
function restored(e: PageTransitionEvent) {
  if (e.persisted && !hostedPreview) void check();
}
onBeforeUnmount(() => {
  window.removeEventListener("qa-session-ended", guest);
  window.removeEventListener("pageshow", restored);
});
</script>
<template>
  <App v-if="state === 'signedIn'" :user="user" @signed-out="guest"
    @profile-updated="profileUpdated" @password-changed="passwordChanged" />
  <div v-else class="login-shell">
    <section class="login-card">
      <div class="login-brand">
        <img src="/favicon.svg" width="42" height="42" alt="" /><span
          >创联教育自动化测试平台</span
        >
      </div>
      <template v-if="state === 'guest'">
        <h1>平台登录</h1>
        <p v-if="notice" class="muted" role="status">{{ notice }}</p>
        <form class="login-form" @submit.prevent="login">
          <label class="field"
            >账号<span class="login-input"
              ><UserRound :size="17" /><input
                v-model.trim="username"
                name="username"
                autocomplete="username"
                required
                maxlength="64" /></span
          ></label>
          <div>
            <label class="field" for="login-password">密码</label
            ><span class="login-input"
              ><LockKeyhole :size="17" /><input
                id="login-password"
                v-model="password"
                name="password"
                :type="visible ? 'text' : 'password'"
                autocomplete="current-password"
                required
                maxlength="256"
                placeholder="输入密码" />
              <button
                type="button"
                class="show-password"
                :aria-label="visible ? '隐藏密码' : '显示密码'"
                :title="visible ? '隐藏密码' : '显示密码'"
                @click="visible = !visible"
              >
                <component :is="visible ? EyeOff : Eye" :size="17" /></button
            ></span>
          </div>
          <p v-if="error" class="error" role="alert">{{ error }}</p>
          <button class="btn primary" :disabled="busy">
            {{ busy ? "登录中…" : "登录" }}
          </button>
        </form>
      </template>
      <template v-else>
        <h1>{{ state === "offline" ? "暂时无法连接平台" : "正在连接平台" }}</h1>
        <p role="status">{{ error || "正在确认登录状态…" }}</p>
        <button v-if="state === 'offline'" class="btn" @click="check">
          重新连接
        </button>
      </template>
    </section>
  </div>
</template>
