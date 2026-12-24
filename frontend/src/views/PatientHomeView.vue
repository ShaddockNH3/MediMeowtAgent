<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowRight,
  ClipboardList,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from 'lucide-vue-next'
import { ApiError, apiFetch, type SessionSummary } from '../api'
import { useAppStore } from '../stores/app'
import PatientTopbar from '../components/PatientTopbar.vue'

type FilterKey = 'ALL' | 'ACTIVE' | 'FOLLOWUP' | 'COMPLETED' | 'SIGNED'

const router = useRouter()
const store = useAppStore()

const sessions = ref<SessionSummary[]>([])
const loading = ref(false)
const loadErr = ref('')
const filter = ref<FilterKey>('ALL')
const keyword = ref('')
const confirmDeleteId = ref<string | null>(null)
const deletingId = ref<string | null>(null)

const stats = computed(() => ({
  active: sessions.value.filter(s => ['IN_PROGRESS', 'NEED_FOLLOWUP', 'DEPARTMENT_MISMATCH'].includes(s.status)).length,
  ready: sessions.value.filter(s => s.status === 'COMPLETED' || s.status === 'RED_FLAG_ESCALATED').length,
  signed: sessions.value.filter(s => s.status === 'SIGNED').length,
}))

const filterTabs: { key: FilterKey; label: string; count: () => number }[] = [
  { key: 'ALL', label: '全部', count: () => sessions.value.length },
  { key: 'ACTIVE', label: '进行中', count: () => sessions.value.filter(s => s.status === 'IN_PROGRESS').length },
  { key: 'FOLLOWUP', label: '待补充', count: () => sessions.value.filter(s => s.status === 'NEED_FOLLOWUP' || s.status === 'DEPARTMENT_MISMATCH').length },
  { key: 'COMPLETED', label: '已生成清单', count: () => sessions.value.filter(s => s.status === 'COMPLETED' || s.status === 'RED_FLAG_ESCALATED').length },
  { key: 'SIGNED', label: '医生已审核', count: () => sessions.value.filter(s => s.status === 'SIGNED').length },
]

const filteredSessions = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return sessions.value.filter(s => {
    if (filter.value === 'ACTIVE' && s.status !== 'IN_PROGRESS') return false
    if (filter.value === 'FOLLOWUP' && !['NEED_FOLLOWUP', 'DEPARTMENT_MISMATCH'].includes(s.status)) return false
    if (filter.value === 'COMPLETED' && !['COMPLETED', 'RED_FLAG_ESCALATED'].includes(s.status)) return false
    if (filter.value === 'SIGNED' && s.status !== 'SIGNED') return false
    if (!kw) return true
    return (
      s.code.toLowerCase().includes(kw) ||
      s.selected_department.toLowerCase().includes(kw) ||
      s.summary.toLowerCase().includes(kw)
    )
  })
})

function statusMeta(st: string) {
  if (st === 'RED_FLAG_ESCALATED') return { cls: 'pill-crit', text: '急危提示' }
  if (st === 'NEED_FOLLOWUP') return { cls: 'pill-warn', text: '待补充' }
  if (st === 'DEPARTMENT_MISMATCH') return { cls: 'pill-warn', text: '建议换科' }
  if (st === 'COMPLETED') return { cls: 'pill-ok', text: '已生成清单' }
  if (st === 'SIGNED') return { cls: 'pill-ok', text: '医生已审核' }
  if (st === 'DEGRADED_FALLBACK') return { cls: 'pill-warn', text: '待人工查看' }
  return { cls: 'pill-sand', text: '进行中' }
}

function triageMeta(lv: string) {
  if (lv === 'RED') return { cls: 'pill-crit', text: '急危红旗' }
  if (lv === 'YELLOW') return { cls: 'pill-warn', text: '优先关注' }
  return { cls: 'pill-sand', text: '常规候诊' }
}

function actionLabel(st: string) {
  if (st === 'SIGNED') return '查看医生意见'
  if (st === 'COMPLETED') return '查看准备清单'
  return '继续问诊'
}

function openSession(s: SessionSummary) {
  if (s.status === 'COMPLETED' || s.status === 'SIGNED') {
    router.push(`/patient/summary/${s.id}`)
    return
  }
  router.push(`/patient/intake/${s.id}`)
}

function formatDate(iso: string) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

async function load() {
  loading.value = true
  loadErr.value = ''
  try {
    await store.loadSkills()
    const data = await apiFetch<{ items: SessionSummary[] }>('/api/sessions')
    sessions.value = data.items
  } catch (err: any) {
    if (err instanceof ApiError && err.status === 401) return
    loadErr.value = err?.message || '记录加载失败，请稍后重试。'
  } finally {
    loading.value = false
  }
}

async function removeSession(id: string) {
  deletingId.value = id
  try {
    await apiFetch(`/api/sessions/${id}`, { method: 'DELETE' })
    sessions.value = sessions.value.filter(s => s.id !== id)
    confirmDeleteId.value = null
    store.showToast('已删除该条预问诊记录')
  } catch (err: any) {
    store.showToast(err?.message || '删除失败')
  } finally {
    deletingId.value = null
  }
}

function startWithDepartment(dept?: string) {
  if (dept) {
    router.push({ path: '/patient/intake', query: { dept } })
    return
  }
  router.push('/patient/intake')
}

onMounted(load)
</script>

<template>
  <div class="min-h-screen bg-[#fcfaf8]">
    <PatientTopbar />

    <main class="max-w-[1160px] mx-auto px-4 sm:px-6 py-7 pb-14">
      <!-- 页头 -->
      <section class="flex flex-wrap items-end justify-between gap-4 mb-6">
        <div class="min-w-0">
          <div class="text-[12.5px] text-[#755760] mb-1">
            {{ store.user?.name ? `你好，${store.user.name}` : '患者中心' }}
          </div>
          <h1 class="text-[26px] sm:text-[30px] font-normal tracking-[-0.03em] text-[#28030f] m-0 mb-1.5">
            我的记录
          </h1>
          <p class="text-[13.5px] text-[#755760] m-0">
            面向常规非急诊门诊预约与候诊阶段；如遇急性重危不适请直接前往急诊或拨打 120。
          </p>
        </div>

        <button type="button" class="btn-mm btn-mm-sun" @click="startWithDepartment()">
          <Plus class="w-4 h-4" />
          <span>新建预问诊</span>
        </button>
      </section>

      <!-- 三栏概览（对齐 Heidi 卡片节奏） -->
      <section class="grid grid-cols-1 sm:grid-cols-3 gap-3.5 sm:gap-4 mb-6">
        <div class="card-mm p-5">
          <div class="text-[32px] font-normal tabular leading-none text-[#28030f] mb-1.5">{{ stats.active }}</div>
          <div class="text-[13px] text-[#755760]">进行中 / 待补充</div>
        </div>
        <div class="bg-[#fbf582] rounded-[24px] p-5 border border-[#f2e864]">
          <div class="text-[32px] font-normal tabular leading-none text-[#28030f] mb-1.5">{{ stats.ready }}</div>
          <div class="text-[13px] text-[#28030f]">已生成准备清单</div>
        </div>
        <div class="card-mm p-5">
          <div class="text-[32px] font-normal tabular leading-none text-[#28030f] mb-1.5">{{ stats.signed }}</div>
          <div class="text-[13px] text-[#755760]">医生已审核</div>
        </div>
      </section>

      <!-- 错误提示 -->
      <div
        v-if="loadErr"
        class="flex flex-wrap items-center justify-between gap-3 p-4 rounded-[18px] bg-[#fceeed] border border-[#f0c2be] text-[#b42318] text-[13.5px] mb-5"
      >
        <span>{{ loadErr }}</span>
        <button type="button" class="btn-mm btn-mm-sm" @click="load">
          <RefreshCw class="w-3.5 h-3.5" />
          <span>重试</span>
        </button>
      </div>

      <!-- 主记录区 -->
      <section class="card-mm overflow-hidden mb-8">
        <div class="px-4 sm:px-6 pt-4 pb-3.5 border-b border-[#f0dfd1] flex flex-col lg:flex-row lg:items-center justify-between gap-3">
          <div class="flex flex-wrap items-center gap-1.5">
            <button
              v-for="tab in filterTabs"
              :key="tab.key"
              type="button"
              class="btn-mm btn-mm-sm h-8 px-3 text-[12.5px]"
              :class="filter === tab.key ? 'btn-mm-bark' : ''"
              @click="filter = tab.key"
            >
              <span>{{ tab.label }}</span>
              <span
                class="tabular text-[12px]"
                :class="filter === tab.key ? 'text-[#f0dfd1]' : 'text-[#755760]'"
              >
                {{ tab.count() }}
              </span>
            </button>
          </div>

          <div class="relative w-full lg:w-[260px]">
            <Search class="w-3.5 h-3.5 text-[#755760] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              v-model="keyword"
              type="search"
              class="input-mm text-[13px] rounded-[10px]"
              style="padding-left: 34px; padding-top: 6px; padding-bottom: 6px; height: 36px;"
              placeholder="搜索编号、科室或症状…"
            />
          </div>
        </div>

        <!-- 加载态 -->
        <div v-if="loading" class="p-8 sm:p-10 space-y-3">
          <div v-for="i in 3" :key="i" class="h-12 rounded-[12px] bg-[#f9f4f1] animate-pulse" />
        </div>

        <!-- 空态 -->
        <div v-else-if="filteredSessions.length === 0" class="px-6 py-12 text-center">
          <div class="w-11 h-11 rounded-[14px] bg-[#f9f4f1] border border-[#f0dfd1] inline-flex items-center justify-center mb-3">
            <ClipboardList class="w-5 h-5 text-[#755760]" />
          </div>
          <div class="text-[15px] font-medium text-[#28030f] mb-1">
            {{ sessions.length === 0 ? '暂无预问诊记录' : '没有符合筛选条件的记录' }}
          </div>
          <p class="text-[13.5px] text-[#755760] m-0" :class="sessions.length > 0 ? 'mb-5' : ''">
            {{ sessions.length === 0 ? '点击右上角「新建预问诊」，选填几项基础信息或直接描述不适即可开始。' : '可以切换筛选状态或清空搜索关键词。' }}
          </p>
          <button
            v-if="sessions.length > 0"
            type="button"
            class="btn-mm btn-mm-sm"
            @click="filter = 'ALL'; keyword = ''"
          >
            重置筛选
          </button>
        </div>

        <!-- 桌面 / 平板表格 -->
        <div v-else>
          <div class="hidden md:block overflow-x-auto">
            <table class="data-table">
              <thead>
                <tr>
                  <th>编号</th>
                  <th>科室</th>
                  <th>主诉摘要</th>
                  <th>分诊提示</th>
                  <th>状态</th>
                  <th>进度</th>
                  <th>更新时间</th>
                  <th style="text-align: right;">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="s in filteredSessions" :key="s.id">
                  <td class="mono text-[12px] text-[#755760] whitespace-nowrap">{{ s.code }}</td>
                  <td class="font-medium text-[#28030f] whitespace-nowrap">{{ s.selected_department }}</td>
                  <td class="max-w-[260px]">
                    <div class="truncate text-[#28030f]">{{ s.summary }}</div>
                  </td>
                  <td class="whitespace-nowrap">
                    <span class="pill-mm" :class="triageMeta(s.triage_level).cls">{{ triageMeta(s.triage_level).text }}</span>
                  </td>
                  <td class="whitespace-nowrap">
                    <span class="pill-mm" :class="statusMeta(s.status).cls">{{ statusMeta(s.status).text }}</span>
                  </td>
                  <td class="tabular text-[12.5px] text-[#755760] whitespace-nowrap">{{ s.followup_round }} / 3</td>
                  <td class="tabular text-[12.5px] text-[#755760] whitespace-nowrap">{{ formatDate(s.updated_at || s.created_at) }}</td>
                  <td class="text-right whitespace-nowrap">
                    <div v-if="confirmDeleteId === s.id" class="inline-flex items-center gap-1.5">
                      <button
                        type="button"
                        class="btn-mm btn-mm-sm text-[#b42318] border-[#f0c2be] bg-[#fceeed] hover:bg-[#fadbd9]"
                        :disabled="deletingId === s.id"
                        @click="removeSession(s.id)"
                      >
                        {{ deletingId === s.id ? '删除中…' : '确认删除' }}
                      </button>
                      <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm" @click="confirmDeleteId = null">
                        取消
                      </button>
                    </div>
                    <div v-else class="inline-flex items-center gap-1">
                      <button type="button" class="btn-mm btn-mm-sm" @click="openSession(s)">
                        <span>{{ actionLabel(s.status) }}</span>
                        <ArrowRight class="w-3.5 h-3.5" />
                      </button>
                      <button
                        v-if="s.status !== 'SIGNED'"
                        type="button"
                        class="btn-mm btn-mm-ghost btn-mm-sm px-2 text-[#755760] hover:text-[#b42318]"
                        aria-label="删除记录"
                        @click="confirmDeleteId = s.id"
                      >
                        <Trash2 class="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- 手机端卡片列表 -->
          <div class="md:hidden divide-y divide-[#f0dfd1]">
            <article v-for="s in filteredSessions" :key="s.id" class="p-4 flex flex-col gap-3">
              <div class="flex items-start justify-between gap-2">
                <div class="min-w-0">
                  <div class="flex items-center gap-2 mb-1">
                    <span class="mono text-[12px] text-[#755760]">{{ s.code }}</span>
                    <span class="text-[12.5px] font-medium text-[#28030f]">{{ s.selected_department }}</span>
                  </div>
                  <div class="text-[14px] text-[#28030f] leading-[1.45] line-clamp-2">{{ s.summary }}</div>
                </div>
                <span class="pill-mm shrink-0" :class="statusMeta(s.status).cls">{{ statusMeta(s.status).text }}</span>
              </div>

              <div class="flex flex-wrap items-center gap-2 text-[12px] text-[#755760]">
                <span class="pill-mm" :class="triageMeta(s.triage_level).cls">{{ triageMeta(s.triage_level).text }}</span>
                <span class="tabular">追问 {{ s.followup_round }} / 3</span>
                <span class="tabular ml-auto">{{ formatDate(s.updated_at || s.created_at) }}</span>
              </div>

              <div class="flex items-center justify-between gap-2 pt-1">
                <template v-if="confirmDeleteId === s.id">
                  <button
                    type="button"
                    class="btn-mm btn-mm-sm flex-1 text-[#b42318] border-[#f0c2be] bg-[#fceeed]"
                    :disabled="deletingId === s.id"
                    @click="removeSession(s.id)"
                  >
                    {{ deletingId === s.id ? '删除中…' : '确认删除' }}
                  </button>
                  <button type="button" class="btn-mm btn-mm-sm" @click="confirmDeleteId = null">取消</button>
                </template>
                <template v-else>
                  <button type="button" class="btn-mm btn-mm-sm flex-1" @click="openSession(s)">
                    <span>{{ actionLabel(s.status) }}</span>
                    <ArrowRight class="w-3.5 h-3.5" />
                  </button>
                  <button
                    v-if="s.status !== 'SIGNED'"
                    type="button"
                    class="btn-mm btn-mm-ghost btn-mm-sm px-2.5 text-[#755760] hover:text-[#b42318]"
                    aria-label="删除记录"
                    @click="confirmDeleteId = s.id"
                  >
                    <Trash2 class="w-3.5 h-3.5" />
                  </button>
                </template>
              </div>
            </article>
          </div>
        </div>
      </section>
    </main>
  </div>
</template>
