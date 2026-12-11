export type User = {
  username: string;
  role: "superadmin" | "submitter";
  displayName?: string;
  roleId?: number;
  roleName?: string;
  menus?: string[];
};

export type WorkspaceRole = {
  id: number;
  name: string;
  menus: string[];
  builtin: number;
  manageable?: boolean;
};

export type RoleCatalog = { roles: WorkspaceRole[]; menus: Record<string, string> };
export const personalMenus = ["my-tickets", "notifications"];
