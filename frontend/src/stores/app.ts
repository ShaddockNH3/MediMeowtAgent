import { defineStore } from 'pinia'
import { ref } from 'vue'
import { apiFetch, getToken, setToken, type SkillItem, type UserInfo } from '../api'

export const useAppStore = defineStore('app', () => {
  const user = ref<UserInfo | null>(null)
  const skills = ref<SkillItem[]>([])
  const toastMsg = ref('')
  let toastTimer: number | undefined

  function showToast(msg: string) {
    toastMsg.value = msg
    if (toastTimer) window.clearTimeout(toastTimer)
    toastTimer = window.setTimeout(() => {
      toastMsg.value = ''
    }, 2800)
  }

  async function restoreSession() {
    if (!getToken()) return
    try {
      user.value = await apiFetch<UserInfo>('/api/auth/me')
    } catch {
      setToken('')
      user.value = null
    }
  }

  async function loadSkills() {
    if (skills.value.length > 0) return
    try {
      const data = await apiFetch<{ items: SkillItem[] }>('/api/skills')
      skills.value = data.items
    } catch {
      skills.value = []
    }
  }

  function logout() {
    setToken('')
    user.value = null
  }

  return { user, skills, toastMsg, showToast, restoreSession, loadSkills, logout }
})
