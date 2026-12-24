import { createRouter, createWebHistory } from 'vue-router'
import { getToken } from './api'
import LandingView from './views/LandingView.vue'
import AuthView from './views/AuthView.vue'
import PatientHomeView from './views/PatientHomeView.vue'
import PatientProfileView from './views/PatientProfileView.vue'
import PatientIntakeView from './views/PatientIntakeView.vue'
import PatientSummaryView from './views/PatientSummaryView.vue'
import DoctorQueueView from './views/DoctorQueueView.vue'
import DoctorWorkbenchView from './views/DoctorWorkbenchView.vue'
import DoctorSkillsView from './views/DoctorSkillsView.vue'
import ProvidersView from './views/ProvidersView.vue'
import TracesView from './views/TracesView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', component: LandingView },
    { path: '/auth', component: AuthView },
    { path: '/patient', component: PatientHomeView, meta: { requiresAuth: true } },
    { path: '/patient/profile', component: PatientProfileView, meta: { requiresAuth: true } },
    { path: '/patient/intake/:id?', component: PatientIntakeView, meta: { requiresAuth: true } },
    { path: '/patient/summary/:id', component: PatientSummaryView, meta: { requiresAuth: true } },
    { path: '/doctor/queue', component: DoctorQueueView, meta: { requiresAuth: true } },
    { path: '/doctor/workbench/:id?', component: DoctorWorkbenchView, meta: { requiresAuth: true } },
    { path: '/doctor/skills', component: DoctorSkillsView, meta: { requiresAuth: true } },
    { path: '/settings/providers', component: ProvidersView, meta: { requiresAuth: true } },
    { path: '/settings/traces', component: TracesView, meta: { requiresAuth: true } },
  ],
})

// 强制登录与基础角色隔离（医生端/系统页仅医生可访问）
router.beforeEach(to => {
  const token = getToken()
  if (to.meta.requiresAuth && !token) {
    return { path: '/auth', query: { next: to.fullPath, role: to.path.startsWith('/doctor') || to.path.startsWith('/settings') ? 'doctor' : 'patient' } }
  }
  if (token && (to.path.startsWith('/doctor') || to.path.startsWith('/settings'))) {
    try {
      const payload = JSON.parse(atob(token.split('.')[1]))
      if (payload.role !== 'doctor') return { path: '/patient' }
    } catch {
      return { path: '/auth' }
    }
  }
  return true
})

export default router
