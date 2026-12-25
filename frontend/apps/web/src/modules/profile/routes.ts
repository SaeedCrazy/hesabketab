import type { RouteRecordRaw } from 'vue-router'

export const profileRoutes: RouteRecordRaw[] = [
  {
    path: '/profile',
    name: 'profile',
    component: () => import('./ProfilePage.vue'),
    meta: { titleKey: 'profile.me.title' },
  },
  {
    path: '/profile/security',
    name: 'profile-security',
    component: () => import('./SecurityPage.vue'),
    meta: { titleKey: 'profile.security.title' },
  },
  {
    path: '/profile/sessions',
    name: 'profile-sessions',
    component: () => import('./SessionsPage.vue'),
    meta: { titleKey: 'profile.sessions.title' },
  },
  {
    path: '/profile/notifications',
    name: 'profile-notifications',
    component: () => import('./NotificationPreferencesPage.vue'),
    meta: { titleKey: 'profile.preferences.title', permission: 'core.notification.self' },
  },
  {
    path: '/notifications',
    name: 'notifications',
    component: () => import('./NotificationsPage.vue'),
    meta: { titleKey: 'profile.inbox.title', permission: 'core.notification.self' },
  },
]
