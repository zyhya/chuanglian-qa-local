<script setup lang="ts">
import { ref } from "vue";
import Modal from "./Modal.vue";
import { api } from "./api";
import type { User } from "./access";

const props = defineProps<{ user: User }>();
const emit = defineEmits<{ close: []; profileUpdated: [name: string]; passwordChanged: [] }>();
const displayName = ref(props.user.displayName || props.user.username);
const currentPassword = ref("");
const newPassword = ref("");
const confirmPassword = ref("");
const pending = ref<"profile" | "password" | null>(null);
const profileError = ref("");
const profileSaved = ref(false);
const passwordError = ref("");

async function saveProfile() {
  if (pending.value || !displayName.value) return;
  pending.value = "profile";
  profileError.value = "";
  profileSaved.value = false;
  try {
    const result = await api("auth/profile", "PATCH", { displayName: displayName.value });
    displayName.value = result.displayName;
    emit("profileUpdated", result.displayName);
    profileSaved.value = true;
  } catch (error) {
    profileError.value = (error as Error).message;
  } finally {
    pending.value = null;
  }
}

async function changePassword() {
  if (pending.value) return;
  passwordError.value = "";
  if (newPassword.value !== confirmPassword.value) {
    passwordError.value = "两次输入的新密码不一致。";
    return;
  }
  pending.value = "password";
  try {
    await api("auth/password", "POST", { currentPassword: currentPassword.value, newPassword: newPassword.value });
    emit("passwordChanged");
  } catch (error) {
    passwordError.value = (error as Error).message;
  } finally {
    pending.value = null;
  }
}
</script>

<template>
  <Modal title="账号设置" @close="!pending && emit('close')">
    <div class="modal-body settings-body">
      <form class="settings-section" aria-labelledby="account-profile-title" @submit.prevent="saveProfile">
        <h3 id="account-profile-title">个人资料</h3>
        <dl class="account-fields">
          <div><dt>登录账号</dt><dd>{{ user.username }}</dd></div>
          <div><dt>角色</dt><dd>{{ user.roleName || '团队成员' }}</dd></div>
        </dl>
        <label class="field">显示姓名
          <input v-model.trim="displayName" autocomplete="nickname" maxlength="64" required
            :disabled="pending === 'profile'" @input="profileSaved = false; profileError = ''" />
        </label>
        <div class="settings-actions">
          <p v-if="profileError" class="error" role="alert">{{ profileError }}</p>
          <p v-else-if="profileSaved" class="settings-saved" role="status">个人资料已保存。</p>
          <button type="submit" class="btn primary" :disabled="!!pending || !displayName || displayName === (user.displayName || user.username)">
            {{ pending === 'profile' ? '保存中…' : '保存资料' }}
          </button>
        </div>
      </form>
      <form class="settings-section" aria-labelledby="account-password-title" @submit.prevent="changePassword">
        <h3 id="account-password-title">修改密码</h3>
        <input type="hidden" name="username" :value="user.username" autocomplete="username" />
        <label class="field">当前密码
          <input v-model="currentPassword" type="password" name="currentPassword" autocomplete="current-password"
            maxlength="256" required :disabled="pending === 'password'" />
        </label>
        <div class="password-fields">
          <label class="field">新密码
            <input v-model="newPassword" type="password" name="newPassword" autocomplete="new-password"
              aria-describedby="account-password-help" minlength="8" maxlength="256" required :disabled="pending === 'password'" />
          </label>
          <label class="field">确认新密码
            <input v-model="confirmPassword" type="password" name="confirmPassword" autocomplete="new-password"
              maxlength="256" required :disabled="pending === 'password'" />
          </label>
        </div>
        <p id="account-password-help" class="field-help">新密码至少 8 个字符。修改后请使用新密码重新登录。</p>
        <div class="settings-actions">
          <p v-if="passwordError" class="error" role="alert">{{ passwordError }}</p>
          <button type="submit" class="btn primary" :disabled="!!pending">
            {{ pending === 'password' ? '更新中…' : '更新密码' }}
          </button>
        </div>
      </form>
    </div>
  </Modal>
</template>

<style scoped>
.settings-body { display:grid; gap:20px; }
.settings-section { display:grid; gap:12px; }
.settings-section + .settings-section { border-top:1px solid var(--line); padding-top:18px; }
.settings-section h3 { margin:0; font-size:16px; }
.account-fields, .password-fields { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:12px; }
.account-fields { margin:0; padding:10px 12px; background:var(--ground); border-radius:8px; }
.account-fields dt { color:var(--secondary); font-size:12px; }
.account-fields dd { margin:4px 0 0; overflow-wrap:anywhere; }
.settings-actions { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
.settings-actions .btn { margin-inline-start:auto; }
.settings-actions p, .settings-section .field-help { margin:0; }
.settings-saved { color:#27674d; font-size:14px; }
@media (max-width:480px) { .password-fields { grid-template-columns:1fr; } }
</style>
