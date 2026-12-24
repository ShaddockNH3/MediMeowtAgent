<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft } from 'lucide-vue-next'
import { ApiError, apiFetch, type SessionSummary } from '../api'
import PatientTopbar from '../components/PatientTopbar.vue'

const route = useRoute()
const router = useRouter()
const session = ref<SessionSummary | null>(null)
const loading = ref(true)
const loadErr = ref('')

const prep = computed(() => session.value?.latest_result?.prep_checklist || {})
const triageBadge = computed(() => {
  const lv = session.value?.triage_level || 'GREEN'
  if (lv === 'RED') return { cls: 'pill-crit', text: '急危红旗' }
  if (lv === 'YELLOW') return { cls: 'pill-warn', text: '优先关注' }
  return { cls: 'pill-ok', text: '常规候诊' }
})

onMounted(async () => {
  loading.value = true
  try {
    session.value = await apiFetch<SessionSummary>(`/api/sessions/${route.params.id}`)
  } catch (err: any) {
    if (!(err instanceof ApiError && err.status === 401)) {
      loadErr.value = err?.message || '无法加载预问诊摘要'
    }
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <div class="min-h-screen bg-[#fcfaf8]">
    <PatientTopbar />

    <div class="max-w-[780px] mx-auto px-4 sm:px-6 py-7 pb-14">
      <div class="mb-4">
        <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm px-2 text-[#755760]" @click="router.push('/patient')">
          <ArrowLeft class="w-3.5 h-3.5" />
          <span>返回我的记录</span>
        </button>
      </div>

      <div v-if="loading" class="card-mm p-8 space-y-3">
        <div class="h-6 w-40 rounded bg-[#f9f4f1] animate-pulse" />
        <div class="h-24 rounded-[16px] bg-[#f9f4f1] animate-pulse" />
      </div>

      <div v-else-if="loadErr" class="card-mm p-7 text-center">
        <div class="text-[15px] text-[#b42318] mb-4">{{ loadErr }}</div>
        <button type="button" class="btn-mm btn-mm-bark btn-mm-sm" @click="router.push('/patient')">返回记录列表</button>
      </div>

      <div v-else-if="session" class="card-mm p-6 sm:p-8">
        <div class="flex flex-wrap items-start justify-between gap-3 mb-5">
          <div>
            <div class="mono text-[12px] text-[#755760]">{{ session.code }} · {{ session.selected_department }}</div>
            <h1 class="text-[24px] sm:text-[26px] font-normal tracking-[-0.02em] m-0 mt-1">{{ session.summary }}</h1>
          </div>
          <span class="pill-mm" :class="triageBadge.cls">
            {{ triageBadge.text }}
          </span>
        </div>

        <div class="card-sand p-5 mb-4">
          <strong class="block mb-2">病情时间线</strong>
          <ul v-if="prep.timeline?.length" class="m-0 pl-5 text-[14px] leading-[1.8]">
            <li v-for="(t, i) in prep.timeline" :key="i">{{ t }}</li>
          </ul>
          <div v-else class="text-[13.5px] text-[#755760]">{{ session.summary }}</div>
        </div>

        <div class="mb-5">
          <strong class="block mb-2">建议携带与询问医生</strong>
          <ul class="m-0 pl-5 text-[14px] leading-[1.85] text-[#755760]">
            <li v-for="(b, i) in (prep.bring_items || [])" :key="'b' + i">{{ b }}</li>
            <li v-for="(q, i) in (prep.questions_for_doctor || [])" :key="'q' + i">{{ q }}</li>
            <li v-if="!prep.bring_items?.length && !prep.questions_for_doctor?.length">携带近期检查报告与既往用药清单备查</li>
          </ul>
        </div>

        <div v-if="session.doctor_plan" class="card-sand p-5 mb-5" style="background: #eef5ef">
          <strong class="block mb-1 text-[#2b6433]">医生审核意见</strong>
          <div class="text-[14px] text-[#28030f] whitespace-pre-wrap">{{ session.doctor_plan }}</div>
        </div>

        <div class="flex flex-wrap items-center justify-end gap-3 pt-4 border-t border-[#f0dfd1]">
          <button type="button" class="btn-mm btn-mm-sm" @click="router.push(`/patient/intake/${session.id}`)">继续补充对话</button>
        </div>
      </div>
    </div>
  </div>
</template>
