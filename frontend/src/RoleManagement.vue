<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { Plus } from "lucide-vue-next";
import Modal from "./Modal.vue";
import { api } from "./api";
import type { RoleCatalog, User, WorkspaceRole } from "./access";

const props = defineProps<{ user?: User }>();
const catalog = ref<RoleCatalog>({ roles: [], menus: {} });
const editing = ref(false);
const roleId = ref<number>();
const name = ref("");
const menus = ref<string[]>([]);
const error = ref("");
const formError = ref("");
const busy = ref(false);
const permitted = computed(() => Object.entries(catalog.value.menus).filter(([key]) =>
  props.user?.role !== "submitter" || props.user.menus?.includes(key),
));

onMounted(async () => {
  try { catalog.value = await api("roles"); }
  catch (e) { error.value = (e as Error).message; }
});
function edit(role?: WorkspaceRole) {
  roleId.value = role?.id;
  name.value = role?.name ?? "";
  menus.value = [...(role?.menus ?? [])];
  formError.value = "";
  editing.value = true;
}
async function save() {
  busy.value = true;
  formError.value = "";
  try {
    const path = "roles" + (roleId.value ? "/" + roleId.value : "");
    const role: WorkspaceRole = await api(path, roleId.value ? "PUT" : "POST", { name: name.value, menus: menus.value });
    const index = catalog.value.roles.findIndex(r => r.id === role.id);
    if (index < 0) catalog.value.roles.push({ ...role, manageable: true });
    else catalog.value.roles[index] = { ...role, manageable: true };
    editing.value = false;
  } catch (e) { formError.value = (e as Error).message; }
  finally { busy.value = false; }
}
</script>

<template>
  <section class="ticket-card">
    <div class="ticket-card-head">
      <h2>角色</h2>
      <button class="btn primary" type="button" @click="edit()"><Plus :size="16" />新增角色</button>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-if="catalog.roles.length" class="table-scroll">
      <table>
        <thead><tr><th>角色</th><th>菜单权限</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="role in catalog.roles" :key="role.id">
            <td>{{ role.name }}<small v-if="role.builtin" class="role-default">默认</small></td>
            <td>{{ role.menus.map(menu => catalog.menus[menu]).join('、') || '暂无菜单' }}</td>
            <td><button v-if="role.manageable" class="text-btn" type="button" :aria-label="'配置菜单 · ' + role.name" @click="edit(role)">配置菜单</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <Modal v-if="editing" :title="roleId ? '配置角色菜单' : '新增角色'" @close="!busy && (editing = false)">
      <form @submit.prevent="save">
        <div class="modal-body">
          <label class="field">角色名称<input v-model.trim="name" maxlength="64" required /></label>
          <fieldset class="input-group role-menu-list">
            <legend>可访问菜单</legend>
            <label v-for="[key,label] in permitted" :key="key">
              <input v-model="menus" type="checkbox" :value="key" />{{ label }}
            </label>
          </fieldset>
          <p v-if="formError" class="error" role="alert">{{ formError }}</p>
        </div>
        <div class="modal-foot">
          <button type="button" class="btn" :disabled="busy" @click="editing = false">取消</button>
          <button class="btn primary" :disabled="busy">保存角色</button>
        </div>
      </form>
    </Modal>
  </section>
</template>

<style scoped>
.role-default { margin-left:8px; color:var(--muted); }
.role-menu-list { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.role-menu-list label { display:flex; align-items:center; gap:7px; }
</style>
