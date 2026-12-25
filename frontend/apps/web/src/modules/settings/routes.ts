import { Building2, FolderDown, Settings, ShieldCheck, UserCog, Users } from '@lucide/vue'
import type { RouteRecordRaw } from 'vue-router'
import { ID } from '../../composables/route-id.ts'

export const settingsRoutes: RouteRecordRaw[] = [
  {
    path: '/settings/members',
    name: 'members',
    component: () => import('./MembersPage.vue'),
    meta: {
      titleKey: 'settings.members.title',
      permission: 'core.member.read',
      nav: { section: 'settings', labelKey: 'shell.nav.members', order: 10, icon: Users },
    },
  },
  {
    path: `/settings/members/${ID}`,
    name: 'member',
    component: () => import('./MemberPage.vue'),
    meta: { titleKey: 'settings.member.title', permission: 'core.member.read' },
  },
  {
    path: '/settings/roles',
    name: 'roles',
    component: () => import('./RolesPage.vue'),
    meta: {
      titleKey: 'settings.roles.title',
      permission: 'core.role.read',
      nav: { section: 'settings', labelKey: 'shell.nav.roles', order: 20, icon: UserCog },
    },
  },
  {
    path: `/settings/roles/${ID}`,
    name: 'role',
    component: () => import('./RolePage.vue'),
    meta: { titleKey: 'settings.role.title', permission: 'core.role.read' },
  },
  {
    path: '/settings/companies',
    name: 'companies',
    component: () => import('./CompaniesPage.vue'),
    meta: {
      titleKey: 'settings.companies.title',
      permission: 'core.company.manage',
      nav: { section: 'settings', labelKey: 'shell.nav.companies', order: 30, icon: Building2 },
    },
  },
  {
    path: '/settings/general',
    name: 'general-settings',
    component: () => import('./GeneralPage.vue'),
    meta: {
      titleKey: 'settings.general.title',
      permission: 'core.setting.read',
      company: true,
      nav: { section: 'settings', labelKey: 'shell.nav.general', order: 40, icon: Settings },
    },
  },
  {
    path: '/settings/approvals',
    name: 'approvals',
    component: () => import('./ApprovalsPage.vue'),
    meta: {
      titleKey: 'settings.approvals.title',
      permission: 'core.approval.policy.manage',
      nav: { section: 'settings', labelKey: 'shell.nav.approvals', order: 50, icon: ShieldCheck },
    },
  },
  {
    path: '/settings/export',
    name: 'export',
    component: () => import('./ExportPage.vue'),
    meta: {
      titleKey: 'settings.export.title',
      permission: 'core.export.create',
      nav: { section: 'settings', labelKey: 'shell.nav.export', order: 60, icon: FolderDown },
    },
  },
]
