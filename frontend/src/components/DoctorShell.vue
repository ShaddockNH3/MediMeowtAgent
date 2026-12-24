<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import { Activity, BookOpen, HeartPulse, Inbox, LogOut, SlidersHorizontal } from 'lucide-vue-next'
import { useAppStore } from '../stores/app'

const route = useRoute()
const router = useRouter()
const store = useAppStore()

const navItems = [
  { label: '接诊队列', path: '/doctor/queue', icon: Inbox },
  { label: '科室规范', path: '/doctor/skills', icon: BookOpen },
  { label: '模型网关', path: '/settings/providers', icon: SlidersHorizontal },
  { label: '执行轨迹', path: '/settings/traces', icon: Activity },
]

function isActive(p: string) {
  if (p === '/doctor/queue' && route.path.startsWith('/doctor/workbench')) return true
  return route.path === p || route.path.startsWith(`${p}/`)
}

function onLogout() {
  store.logout()
  store.showToast('已退出登录')
  router.push('/auth?role=doctor')
}
</script>

<template>
  <div class="min-h-screen grid grid-cols-1 lg:grid-cols-[224px_minmax(0,1fr)] bg-[#fcfaf8]">
    <aside class="bg-[#f9f4f1] border-b lg:border-b-0 lg:border-r border-[#f0dfd1] px-3.5 py-3.5 lg:py-5 flex flex-col justify-between gap-3">
      <div>
        <div class="flex items-center justify-between gap-2 px-1">
          <button
            type="button"
            class="inline-flex items-center gap-2 border-none bg-transparent text-[#28030f] font-semibold text-[16px] cursor-pointer p-0"
            @click="router.push('/doctor/queue')"
          >
            <HeartPulse class="w-5 h-5" />
            <span>MedMind</span>
          </button>

          <button
            type="button"
            class="lg:!hidden btn-mm btn-mm-ghost btn-mm-sm px-2 text-[#755760]"
            aria-label="退出登录"
            @click="onLogout"
          >
            <LogOut class="w-4 h-4" />
          </button>
        </div>

        <nav class="flex lg:flex-col gap-1 mt-3 lg:mt-5 overflow-x-auto pb-1 lg:pb-0">
          <button
            v-for="item in navItems"
            :key="item.path"
            type="button"
            class="inline-flex items-center gap-1.5 sm:gap-2 px-2.5 sm:px-3 py-2 rounded-[12px] text-[12.5px] sm:text-[13.5px] border-none cursor-pointer whitespace-nowrap shrink-0 text-left"
            :class="isActive(item.path) ? 'bg-[#28030f] text-[#f9f4f1] font-medium' : 'bg-transparent text-[#755760] hover:bg-[#f6ece4] hover:text-[#28030f]'"
            @click="router.push(item.path)"
          >
            <component :is="item.icon" class="w-3.5 h-3.5 sm:w-4 sm:h-4 shrink-0" />
            <span>{{ item.label }}</span>
          </button>
        </nav>
      </div>

      <div class="hidden lg:flex items-center justify-between text-[12.5px] text-[#755760] pt-3 border-t border-[#f0dfd1]">
        <span class="truncate">{{ store.user?.name || '值班医师' }}</span>
        <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm px-2" @click="onLogout">退出</button>
      </div>
    </aside>

    <main class="min-w-0 p-4 sm:p-6 lg:p-7">
      <slot />
    </main>
  </div>
</template>
