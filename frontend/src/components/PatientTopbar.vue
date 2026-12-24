<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import { FileHeart, HeartPulse, LogOut, UserRound } from 'lucide-vue-next'
import { useAppStore } from '../stores/app'

const route = useRoute()
const router = useRouter()
const store = useAppStore()

function onLogout() {
  store.logout()
  store.showToast('已退出登录')
  router.push('/auth?role=patient')
}
</script>

<template>
  <header
    class="sticky top-0 z-30 h-16 px-4 sm:px-6 border-b border-[#f0dfd1]"
    style="background: rgb(255 255 255 / 0.86); backdrop-filter: blur(10px);"
  >
    <div class="max-w-[1160px] mx-auto h-full flex items-center justify-between gap-2 sm:gap-3">
      <button
        type="button"
        class="inline-flex items-center gap-2 border-none bg-transparent text-[#28030f] font-semibold text-[16px] cursor-pointer whitespace-nowrap shrink-0 p-0"
        @click="router.push('/patient')"
      >
        <HeartPulse class="w-5 h-5 text-[#28030f]" />
        <span>MedMind</span>
      </button>

      <div class="inline-flex items-center gap-1.5 sm:gap-2 shrink-0 min-w-0">
        <button
          type="button"
          class="btn-mm btn-mm-sm px-2.5 sm:px-3 text-[12.5px]"
          :class="route.path === '/patient/profile' ? 'btn-mm-bark' : ''"
          @click="router.push('/patient/profile')"
        >
          <FileHeart class="w-3.5 h-3.5 shrink-0" />
          <span class="hidden sm:inline">健康档案</span>
          <span class="sm:hidden">档案</span>
        </button>

        <div
          v-if="store.user"
          class="hidden sm:inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-full bg-[#f9f4f1] border border-[#f0dfd1] text-[12.5px] text-[#28030f] max-w-[170px]"
          :title="store.user.name"
        >
          <UserRound class="w-3.5 h-3.5 text-[#755760] shrink-0" />
          <span class="truncate">{{ store.user.name }}</span>
        </div>

        <button
          type="button"
          class="btn-mm btn-mm-ghost btn-mm-sm px-2 sm:px-3 text-[#755760] hover:text-[#28030f]"
          aria-label="退出登录"
          @click="onLogout"
        >
          <LogOut class="w-3.5 h-3.5 shrink-0" />
          <span class="hidden sm:inline">退出</span>
        </button>
      </div>
    </div>
  </header>
</template>
