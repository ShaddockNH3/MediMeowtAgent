<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ApiError, apiFetch, type SessionSummary } from '../api'
import { useAppStore } from '../stores/app'
import DoctorShell from '../components/DoctorShell.vue'
import Picker from '../components/Picker.vue'

const router = useRouter()
const store = useAppStore()
const items = ref<SessionSummary[]>([])
const stats = ref({ pending: 0, red_flag: 0, flagged: 0, signed: 0 })
const filter = ref<'ALL' | 'RED' | 'YELLOW' | 'GREEN'>('ALL')
const deptFilter = ref('全部科室')
const flaggedOnly = ref(false)
const loadErr = ref('')
const PAGE_SIZE = 30
const visibleLimit = ref(PAGE_SIZE)

const visibleItems = computed(() => items.value.slice(0, visibleLimit.value))
const remainingCount = computed(() => Math.max(0, items.value.length - visibleLimit.value))

const deptPickerOptions = computed(() => [
  '全部科室',
  ...store.skills.filter(s => !s.is_fallback).map(s => s.department),
])

function statusLabel(st: string) {
  const map: Record<string, string> = {
    IN_PROGRESS: '进行中',
    NEED_FOLLOWUP: '待患者补充',
    COMPLETED: '待医生审核',
    RED_FLAG_ESCALATED: '急危已提示',
    DEPARTMENT_MISMATCH: '科室待核查',
    DEGRADED_FALLBACK: '人工兜底',
    SIGNED: '已签署',
  }
  return map[st] || st
}

async function load() {
  loadErr.value = ''
  try {
    const params = new URLSearchParams()
    if (filter.value !== 'ALL') params.set('level', filter.value)
    if (deptFilter.value && deptFilter.value !== '全部科室') params.set('department', deptFilter.value)
    if (flaggedOnly.value) params.set('flagged_only', 'true')
    const qs = params.toString() ? `?${params.toString()}` : ''
    const data = await apiFetch<{ stats: typeof stats.value; items: SessionSummary[] }>(`/api/doctor/queue${qs}`)
    items.value = data.items
    stats.value = data.stats
  } catch (err: any) {
    if (err instanceof ApiError && err.status === 401) return
    loadErr.value = err?.message || '队列加载失败'
  }
}

watch([filter, deptFilter, flaggedOnly], () => {
  visibleLimit.value = PAGE_SIZE
  load()
})
onMounted(async () => {
  await store.loadSkills()
  await load()
})
</script>

<template>
  <DoctorShell>
    <h1 class="text-[26px] sm:text-[28px] font-normal tracking-[-0.03em] m-0 mb-5">接诊队列</h1>

    <div v-if="loadErr" class="p-4 rounded-[18px] bg-[#fceeed] border border-[#f0c2be] text-[#b42318] text-[13.5px] mb-4">
      {{ loadErr }}
    </div>

    <div class="grid grid-cols-2 sm:grid-cols-4 gap-4 mb-5">
      <div class="card-mm p-5"><div class="text-[32px] tabular leading-none mb-1">{{ stats.pending }}</div><div class="text-[13px] text-[#755760]">待审核记录</div></div>
      <div class="bg-[#fbf582] rounded-[24px] p-5"><div class="text-[32px] tabular leading-none mb-1">{{ stats.red_flag }}</div><div class="text-[13px] text-[#28030f]">急危红旗</div></div>
      <div class="bg-[#fcf3e1] rounded-[24px] p-5"><div class="text-[32px] tabular leading-none mb-1">{{ stats.flagged }}</div><div class="text-[13px] text-[#8c5209]">待人工复核</div></div>
      <div class="card-mm p-5"><div class="text-[32px] tabular leading-none mb-1">{{ stats.signed }}</div><div class="text-[13px] text-[#755760]">已签署</div></div>
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
      <div class="flex flex-wrap gap-1.5">
        <button
          v-for="f in ([['ALL', '全部'], ['RED', '急危红旗'], ['YELLOW', '优先关注'], ['GREEN', '常规候诊']] as const)"
          :key="f[0]"
          type="button"
          class="btn-mm btn-mm-sm"
          :class="filter === f[0] ? 'btn-mm-bark' : ''"
          @click="filter = f[0]"
        >
          {{ f[1] }}
        </button>
        <button
          type="button"
          class="btn-mm btn-mm-sm"
          :class="flaggedOnly ? 'bg-[#fcf3e1] border-[#ebd4a4] text-[#8c5209]' : ''"
          @click="flaggedOnly = !flaggedOnly"
        >
          仅看核查提醒
        </button>
      </div>

      <div class="w-[168px]">
        <Picker v-model="deptFilter" :options="deptPickerOptions" full-width />
      </div>
    </div>

    <!-- 窄屏卡片视图：避免 802px 表格在 390px 手机下横向滚动 -->
    <div class="sm:hidden space-y-3">
      <div v-if="items.length === 0" class="card-mm text-center text-[#755760] py-8 px-4 text-[13.5px]">
        队列暂无符合条件的记录。
      </div>
      <button
        v-for="r in visibleItems"
        :key="`m_${r.id}`"
        type="button"
        class="card-mm w-full text-left p-4 border-none cursor-pointer block"
        @click="router.push(`/doctor/workbench/${r.id}`)"
      >
        <div class="flex items-center justify-between gap-2 mb-1.5">
          <div class="flex items-center gap-2 min-w-0">
            <span class="font-medium text-[14.5px] text-[#28030f] truncate">{{ r.patient_label }}</span>
            <span class="mono text-[12px] text-[#755760] shrink-0">{{ r.code }}</span>
          </div>
          <span class="pill-mm shrink-0" :class="r.triage_level === 'RED' ? 'pill-crit' : r.triage_level === 'YELLOW' ? 'pill-warn' : 'pill-ok'">
            {{ r.triage_level === 'RED' ? '急危红旗' : r.triage_level === 'YELLOW' ? '优先关注' : '常规候诊' }}
          </span>
        </div>
        <div class="text-[13px] text-[#28030f] line-clamp-2 mb-2">{{ r.summary }}</div>
        <div class="flex items-center justify-between gap-2 text-[12px] text-[#755760]">
          <span>{{ r.selected_department }}</span>
          <span>
            {{ statusLabel(r.status) }}
            <span v-if="r.flagged_review" class="ml-1 text-[#8c5209]">· 核查</span>
          </span>
        </div>
      </button>
    </div>

    <div class="hidden sm:block card-mm py-2 overflow-x-auto">
      <table class="data-table">
        <thead><tr><th>编号</th><th>患者</th><th>科室</th><th>分诊级别</th><th>主诉摘要</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-if="items.length === 0">
            <td colspan="6" class="text-center text-[#755760] py-8">队列暂无符合条件的记录。</td>
          </tr>
          <tr v-for="r in visibleItems" :key="r.id" class="cursor-pointer" @click="router.push(`/doctor/workbench/${r.id}`)">
            <td class="mono text-[12px] text-[#755760] whitespace-nowrap">{{ r.code }}</td>
            <td class="font-medium whitespace-nowrap">{{ r.patient_label }}</td>
            <td class="whitespace-nowrap">{{ r.selected_department }}</td>
            <td class="whitespace-nowrap">
              <span class="pill-mm" :class="r.triage_level === 'RED' ? 'pill-crit' : r.triage_level === 'YELLOW' ? 'pill-warn' : 'pill-ok'">
                {{ r.triage_level === 'RED' ? '急危红旗' : r.triage_level === 'YELLOW' ? '优先关注' : '常规候诊' }}
              </span>
            </td>
            <td class="max-w-[280px] truncate">{{ r.summary }}</td>
            <td class="text-[12.5px] text-[#755760] whitespace-nowrap">
              {{ statusLabel(r.status) }}
              <span v-if="r.flagged_review" class="ml-1 text-[#8c5209]">· 核查</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="remainingCount > 0" class="flex justify-center mt-4">
      <button
        type="button"
        class="btn-mm"
        @click="visibleLimit += PAGE_SIZE"
      >
        加载更多（剩余 {{ remainingCount }} 条）
      </button>
    </div>
  </DoctorShell>
</template>
