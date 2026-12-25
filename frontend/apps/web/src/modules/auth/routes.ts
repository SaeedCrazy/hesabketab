import type { RouteRecordRaw } from 'vue-router'
import { ID } from '../../composables/route-id.ts'

export const authRoutes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('./LoginPage.vue'),
    meta: { audience: 'guest', layout: 'blank', titleKey: 'auth.login.title' },
  },
  {
    path: '/forgot-password',
    name: 'forgot-password',
    component: () => import('./ForgotPasswordPage.vue'),
    meta: { audience: 'guest', layout: 'blank', titleKey: 'auth.reset.title' },
  },
  {
    path: '/second-factor',
    name: 'second-factor',
    component: () => import('./SecondFactorPage.vue'),
    meta: { audience: 'signed-in', layout: 'blank', titleKey: 'auth.factor.title' },
  },
  {
    path: `/invitation/${ID}`,
    name: 'invitation',
    component: () => import('./InvitationPage.vue'),
    meta: { audience: 'anyone', layout: 'blank', titleKey: 'auth.invitation.title' },
  },
  {
    path: '/handoff',
    name: 'handoff',
    component: () => import('./HandoffPage.vue'),
    meta: { audience: 'anyone', layout: 'blank', titleKey: 'auth.handoff.title' },
  },
  {
    path: '/businesses',
    name: 'businesses',
    component: () => import('./BusinessesPage.vue'),
    meta: { audience: 'signed-in', layout: 'blank', titleKey: 'auth.businesses.title' },
  },
]
