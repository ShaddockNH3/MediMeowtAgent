<script setup lang="ts">
import { onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { setUnauthorizedHandler } from './api'
import { useAppStore } from './stores/app'

const store = useAppStore()
const router = useRouter()
const route = useRoute()

setUnauthorizedHandler(() => {
  const hadAuth = Boolean(store.user || localStorage.getItem('medmind_token'))
  store.logout()
  if (hadAuth && route.meta.requiresAuth) {
    store.showToast('登录状态已失效，请重新登录')
    router.replace({
      path: '/auth',
      query: {
        role: route.path.startsWith('/doctor') || route.path.startsWith('/settings') ? 'doctor' : 'patient',
        next: route.fullPath,
      },
    })
  }
})

onMounted(() => {
  store.restoreSession()
  store.loadSkills()
})
</script>

<template>
  <router-view />
  <div
    v-if="store.toastMsg"
    class="fixed bottom-5 right-5 z-[200] bg-[#28030f] text-[#f9f4f1] px-4 py-2.5 rounded-[12px] text-[13px] max-w-[340px]"
    style="box-shadow: 0 12px 36px rgb(40 3 15 / 0.14)"
    role="status"
  >
    {{ store.toastMsg }}
  </div>
</template>
