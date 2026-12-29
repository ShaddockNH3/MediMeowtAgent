<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Activity,
  AlertCircle,
  ArrowLeft,
  Camera,
  CheckCircle2,
  ChevronDown,
  CircleDashed,
  FileHeart,
  FileScan,
  Sparkles,
} from 'lucide-vue-next'
import {
  ApiError,
  apiFetch,
  reopenSession,
  streamIntakeMessage,
  switchSessionDepartment,
  type PatientProfile,
  type QuestionItem,
  type QuestionnaireSchema,
  type SessionSummary,
  type SlotCoverageItem,
  type VitalsSnapshot,
} from '../api'
import { useAppStore } from '../stores/app'
import PatientTopbar from '../components/PatientTopbar.vue'

const route = useRoute()
const router = useRouter()
const store = useAppStore()

const session = ref<SessionSummary | null>(null)
const profiles = ref<PatientProfile[]>([])
const selectedProfileId = ref<string>('')
const schema = ref<QuestionnaireSchema>({ universal: [], by_department: {} })
const dept = ref('皮肤科')
const visitType = ref<'INITIAL' | 'FOLLOWUP'>('INITIAL')
const priorMeds = ref('')
const priorExams = ref('')
const iceConcern = ref('')
const answers = ref<Record<string, string | string[]>>({})
const vitals = ref<VitalsSnapshot>({
  temperature_c: '',
  systolic_bp: '',
  diastolic_bp: '',
  heart_rate: '',
  spo2: '',
  glucose_mmol: '',
  weight_kg: '',
})
const skipQuestionnaire = ref(false)
const showSubmittedQ = ref(false)
const showSubmittedProfile = ref(false)
const inputText = ref('')
const followupDraftAnswers = ref<Record<string, string>>({})
const sending = ref(false)
const loadErr = ref('')
const liveSteps = ref<{ node: string; status: string; elapsed_ms: number; summary: string }[]>([])
const pendingAttachments = ref<{ id: string; ev_id: string; filename: string; kind: string }[]>([])
const skinInput = ref<HTMLInputElement | null>(null)
const labInput = ref<HTMLInputElement | null>(null)

const NODE_LABELS: Record<string, string> = {
  privacy_redact: '隐私脱敏',
  check_red_flags: '急危规则与体征初筛',
  guard_classify: '前置语义守卫',
  escalate_red_flag: '急诊升级提示',
  inspect_image: '患处照片观察',
  parse_lab_report: '化验单提取',
  inspect_attachment: '附件处理',
  load_dept_skill: '读取科室要点',
  route_and_assess: '复杂度评估与分流',
  followup_turn: '轻量追问生成',
  synthesize_soap: '终稿简报合成',
  analyze_and_draft: '缺口分析与简报生成',
  verify_draft: '合规与溯源核查',
  revise_draft: '定向合规修订',
  urgency_review: '语义急危复核',
}

const COMPLEXITY_LABELS: Record<string, string> = {
  SIMPLE: '简单随访',
  STANDARD: '常规初诊',
  COMPLEX: '复杂鉴别',
}

const activeSuggestedDept = computed(() =>
  session.value?.latest_result?.suggested_department || session.value?.suggested_department || '',
)
const showSwitchDeptCard = computed(
  () =>
    session.value?.status === 'DEPARTMENT_MISMATCH' &&
    Boolean(activeSuggestedDept.value) &&
    activeSuggestedDept.value !== dept.value,
)
const maxRoundsDisplay = computed(() => session.value?.adaptive_max_rounds || latestResult.value?.adaptive_max_rounds || 6)
const complexityLabel = computed(() => COMPLEXITY_LABELS[session.value?.complexity_tier || latestResult.value?.complexity_tier || 'STANDARD'] || '常规初诊')
const latestFollowupCount = computed(() => {
  const last = messages.value[messages.value.length - 1]
  return last?.role === 'assistant' ? (last.followup_questions?.length || 0) : 0
})
const hasDraftFollowupAnswers = computed(() => Object.values(followupDraftAnswers.value).some(v => Boolean(v.trim())))

function selectFollowupOption(slot: string, opt: string, totalQuestions: number) {
  if (sending.value) return
  if (totalQuestions <= 1) {
    submitTurn({ text: `${slot}：${opt}` })
    return
  }
  const cur = followupDraftAnswers.value[slot]
  followupDraftAnswers.value = {
    ...followupDraftAnswers.value,
    [slot]: cur === opt ? '' : opt,
  }
}

async function submitBatchedFollowup(questions: { slot: string; question: string }[]) {
  if (sending.value) return
  const parts: string[] = []
  for (const q of questions) {
    const val = (followupDraftAnswers.value[q.slot] || '').trim()
    if (val) parts.push(`${q.slot}：${val}`)
  }
  const extra = inputText.value.trim()
  if (extra) parts.push(extra)
  if (!parts.length) return
  followupDraftAnswers.value = {}
  await submitTurn({ text: parts.join('；') })
}

async function handleSwitchDepartment() {
  if (!session.value || !activeSuggestedDept.value || sending.value) return
  sending.value = true
  try {
    const updated = await switchSessionDepartment(session.value.id, activeSuggestedDept.value)
    session.value = updated
    dept.value = updated.selected_department
    followupDraftAnswers.value = {}
    store.showToast(`已改挂至「${updated.selected_department}」，继续补充即可`)
  } catch (err: any) {
    store.showToast(err?.message || '转科失败')
  } finally {
    sending.value = false
  }
}

async function handleReopenSession() {
  if (!session.value || sending.value) return
  sending.value = true
  try {
    const updated = await reopenSession(session.value.id)
    session.value = updated
    store.showToast('已重新打开补充通道，请输入新情况')
  } catch (err: any) {
    store.showToast(err?.message || '无法重新打开')
  } finally {
    sending.value = false
  }
}

const activeProfile = computed<PatientProfile | null>(
  () => profiles.value.find(p => p.id === selectedProfileId.value) || profiles.value[0] || null,
)
const snapshotProfile = computed<Partial<PatientProfile> | null>(() => {
  const sn = session.value?.profile_snapshot
  if (sn && Object.keys(sn).length) return sn
  return null
})

const deptOptions = computed(() =>
  store.skills.length
    ? store.skills.filter(s => !s.is_fallback).map(s => s.department)
    : ['皮肤科', '呼吸内科', '消化内科', '儿科', '耳鼻喉科', '心内科', '妇科', '骨科', '神经内科', '内分泌科', '眼科', '泌尿外科'],
)

const priorMedChips = computed(() => schema.value.prior_med_chips || ['暂未用药', '退烧药', '止痛药', '抗生素', '外用药膏/激素药膏', '中成药/感冒药'])
const iceConcernChips = computed(() => schema.value.ice_concern_chips || ['想知道严不严重', '想确认要不要做检查', '复查指标或调药', '担心用药安全/过敏'])

function toggleTextChip(target: 'meds' | 'ice', chip: string) {
  const refObj = target === 'meds' ? priorMeds : iceConcern
  const cur = refObj.value.split('、').map(s => s.trim()).filter(Boolean)
  if (chip === '暂未用药') {
    refObj.value = cur.includes(chip) ? '' : chip
    return
  }
  const filtered = cur.filter(x => x !== '暂未用药')
  const idx = filtered.indexOf(chip)
  if (idx >= 0) filtered.splice(idx, 1)
  else filtered.push(chip)
  refObj.value = filtered.join('、')
}

const currentDeptQuestions = computed<QuestionItem[]>(() => schema.value.by_department[dept.value] || [])
// 如果已关联健康档案，就自动过滤掉已由档案覆盖的「就诊对象 / 过敏史」问题，避免重复询问！
const filteredUniversal = computed<QuestionItem[]>(() => {
  const pf = activeProfile.value
  return schema.value.universal.filter(item => {
    if (pf && item.key === '就诊对象') return false
    if (pf && pf.allergy_status !== 'UNKNOWN' && item.key === '过敏史') return false
    return true
  })
})

const messages = computed(() => session.value?.messages || [])
const isPreStart = computed(() => messages.value.length === 0)
const latestResult = computed(() => session.value?.latest_result || {})
const isRed = computed(() => session.value?.triage_level === 'RED')

const submittedQEntries = computed(() => {
  const q = session.value?.questionnaire || {}
  return Object.entries(q).filter(([, v]) => Boolean(String(v).trim()))
})

const hasAnyVitals = computed(() =>
  Object.values(vitals.value).some(v => v !== undefined && v !== null && String(v).trim() !== ''),
)

const selectedAnswerCount = computed(() =>
  Object.values(answers.value).filter(v => (Array.isArray(v) ? v.length > 0 : Boolean(String(v).trim()))).length,
)

const canStart = computed(
  () =>
    !sending.value &&
    (Boolean(inputText.value.trim()) ||
      selectedAnswerCount.value > 0 ||
      hasAnyVitals.value ||
      pendingAttachments.value.length > 0),
)

const triageBadge = computed(() => {
  const lv = session.value?.triage_level || 'GREEN'
  if (lv === 'RED') return { cls: 'pill-crit', text: '急危红旗' }
  if (lv === 'YELLOW') return { cls: 'pill-warn', text: '优先关注' }
  return { cls: 'pill-ok', text: '常规候诊' }
})

const activeRequiredSlots = computed<string[]>(() => {
  const sk = store.skills.find(s => s.department === dept.value)
  return sk?.required_slots || []
})

// 阶段 1 实时预览（同时认档案 [档1] + 自测体征/轻问卷 [表1]）
const coverageList = computed<SlotCoverageItem[]>(() => {
  const fromAgent = latestResult.value?.slot_coverage as SlotCoverageItem[] | undefined
  if (fromAgent?.length) return fromAgent
  const pf = activeProfile.value
  return activeRequiredSlots.value.map(slot => {
    if (pf) {
      if (slot.includes('过敏') && pf.allergy_status !== 'UNKNOWN') {
        const val =
          pf.allergy_status === 'DENIED'
            ? '否认已知过敏'
            : (pf.allergies || []).map(a => a.substance).filter(Boolean).join('、') || '有过敏史'
        return { slot, filled: true, value: val, source: '档1' }
      }
      if ((slot.includes('年龄') || slot.includes('体重')) && (pf.age_label || pf.weight_kg)) {
        const parts = [pf.age_label, pf.weight_kg ? `${pf.weight_kg}kg` : ''].filter(Boolean).join(' / ')
        return { slot, filled: true, value: parts, source: '档1' }
      }
      if (slot.includes('既往') && pf.pmh?.length) {
        return { slot, filled: true, value: pf.pmh.join('、'), source: '档1' }
      }
    }
    if ((slot.includes('体温') || slot.includes('发热')) && String(vitals.value.temperature_c || '').trim()) {
      return { slot, filled: true, value: `${vitals.value.temperature_c}℃（自测）`, source: '表1' }
    }
    const matchedKey = Object.keys(answers.value).find(k => {
      const val = answers.value[k]
      const hasVal = Array.isArray(val) ? val.length > 0 : Boolean(String(val).trim())
      if (!hasVal) return false
      return (
        slot === k ||
        slot.includes(k) ||
        k.includes(slot) ||
        (slot.includes('体温') && k.includes('体温')) ||
        (slot.includes('发热') && k.includes('体温')) ||
        (slot.includes('年龄') && k.includes('年龄')) ||
        (slot.includes('精神') && k.includes('精神')) ||
        (slot.includes('进食') && k.includes('进食')) ||
        (slot.includes('症状') && k.includes('症状')) ||
        (slot.includes('部位') && (k.includes('部位') || k.includes('侧别'))) ||
        ((slot.includes('痒') || slot.includes('渗出')) &&
          (Array.isArray(val) ? val.join('、') : String(val)).match(/痒|痛|渗出|水疱/))
      )
    })
    if (matchedKey) {
      const rawVal = answers.value[matchedKey]
      const textVal = Array.isArray(rawVal) ? rawVal.join('、') : String(rawVal)
      return { slot, filled: true, value: textVal, source: '表1' }
    }
    return { slot, filled: false, value: '', source: '' }
  })
})

const filledCount = computed(() => coverageList.value.filter(i => i.filled).length)
const coveragePct = computed(() =>
  coverageList.value.length ? Math.round((filledCount.value / coverageList.value.length) * 100) : 0,
)

function allergySummary(pf: Partial<PatientProfile>) {
  if (pf.allergy_status === 'DENIED') return { cls: 'pill-ok', text: '否认已知过敏' }
  if (pf.allergy_status === 'PRESENT') {
    const names = (pf.allergies || []).map(a => a.substance).filter(Boolean).join('、')
    return { cls: 'pill-crit', text: names ? `过敏：${names}` : '有过敏史' }
  }
  return { cls: 'pill-warn', text: '过敏史待核实' }
}

function isOptionSelected(item: QuestionItem, opt: string): boolean {
  const val = answers.value[item.key]
  if (item.multi) return Array.isArray(val) && val.includes(opt)
  return val === opt
}

function toggleOption(item: QuestionItem, opt: string) {
  if (item.multi) {
    const cur = Array.isArray(answers.value[item.key]) ? [...(answers.value[item.key] as string[])] : []
    const idx = cur.indexOf(opt)
    if (idx >= 0) cur.splice(idx, 1)
    else cur.push(opt)
    answers.value = { ...answers.value, [item.key]: cur }
  } else {
    answers.value = { ...answers.value, [item.key]: answers.value[item.key] === opt ? '' : opt }
  }
}

function selectDept(nextDept: string) {
  if (dept.value === nextDept) return
  const oldKeys = new Set((schema.value.by_department[dept.value] || []).map(q => q.key))
  const nextAnswers: Record<string, string | string[]> = {}
  for (const [k, v] of Object.entries(answers.value)) {
    if (!oldKeys.has(k)) nextAnswers[k] = v
  }
  answers.value = nextAnswers
  dept.value = nextDept
}

function selectProfile(pf: PatientProfile) {
  selectedProfileId.value = pf.id
  if (pf.relation === '儿童' && deptOptions.value.includes('儿科')) {
    selectDept('儿科')
  }
}

function cleanQuestionnairePayload(): Record<string, string | string[]> {
  const out: Record<string, string | string[]> = {}
  for (const [k, v] of Object.entries(answers.value)) {
    if (Array.isArray(v) && v.length > 0) out[k] = v
    else if (typeof v === 'string' && v.trim()) out[k] = v.trim()
  }
  return out
}

function cleanVitalsPayload(): VitalsSnapshot | undefined {
  const out: Record<string, string | number> = {}
  for (const [k, v] of Object.entries(vitals.value)) {
    if (v !== undefined && v !== null && String(v).trim() !== '') {
      out[k] = k === 'measured_at' ? String(v).trim() : Number(v)
    }
  }
  return Object.keys(out).length ? (out as VitalsSnapshot) : undefined
}

function sourceLabel(src: string) {
  if (src === '档1') return '档案'
  if (src === '表1') return '问卷'
  if (src.startsWith('图')) return '照片'
  if (src.startsWith('单')) return '化验单'
  if (src) return '口述'
  return '待补充'
}

async function initView() {
  loadErr.value = ''
  try {
    await store.loadSkills()
    const [qs, pfRes] = await Promise.all([
      apiFetch<QuestionnaireSchema>('/api/intake/questionnaires'),
      apiFetch<{ items: PatientProfile[] }>('/api/profiles'),
    ])
    schema.value = qs
    profiles.value = pfRes.items
    if (pfRes.items.length > 0 && !selectedProfileId.value) {
      selectedProfileId.value = pfRes.items[0].id
      if (pfRes.items[0].relation === '儿童' && deptOptions.value.includes('儿科')) {
        dept.value = '儿科'
      }
    }
  } catch {
    // 非阻断
  }

  const id = route.params.id as string | undefined
  if (id) {
    try {
      session.value = await apiFetch<SessionSummary>(`/api/sessions/${id}`)
      dept.value = session.value.selected_department || '皮肤科'
    } catch (err: any) {
      if (err instanceof ApiError && err.status === 401) return
      loadErr.value = err?.message || '无法加载该会话'
    }
  } else {
    session.value = null
    answers.value = {}
    const qDept = route.query.dept as string | undefined
    if (qDept && deptOptions.value.includes(qDept)) {
      dept.value = qDept
    }
  }
}

async function ensureCreatedSession(): Promise<SessionSummary> {
  if (session.value) return session.value
  const s = await apiFetch<SessionSummary>('/api/sessions', {
    method: 'POST',
    body: JSON.stringify({ selected_department: dept.value }),
  })
  session.value = s
  await router.replace(`/patient/intake/${s.id}`)
  return s
}

async function onUpload(e: Event, kind: 'skin_photo' | 'lab_report') {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  try {
    const active = await ensureCreatedSession()
    const fd = new FormData()
    fd.append('file', file)
    fd.append('kind', kind)
    const att = await apiFetch<{ id: string; ev_id: string; filename: string; kind: string }>(
      `/api/sessions/${active.id}/attachments`,
      { method: 'POST', body: fd },
    )
    pendingAttachments.value.push(att)
    store.showToast(`已添加${kind === 'lab_report' ? '化验单' : '患处照片'}：${att.filename}`)
  } catch (err: any) {
    store.showToast(err?.message || '上传失败')
  } finally {
    input.value = ''
  }
}

async function submitTurn(opts: { text?: string; includeQuestionnaire?: boolean; forceComplete?: boolean } = {}) {
  if (sending.value) return
  const text = (opts.text ?? inputText.value).trim()
  const qPayload = opts.includeQuestionnaire && !skipQuestionnaire.value ? cleanQuestionnairePayload() : {}
  const vPayload = opts.includeQuestionnaire ? cleanVitalsPayload() : undefined
  const attIds = pendingAttachments.value.map(a => a.id)

  if (!text && Object.keys(qPayload).length === 0 && !vPayload && attIds.length === 0 && !opts.forceComplete) {
    return
  }

  sending.value = true
  liveSteps.value = []
  inputText.value = ''
  pendingAttachments.value = []

  try {
    const active = await ensureCreatedSession()
    const flatQ: Record<string, string> = {}
    for (const [k, v] of Object.entries(qPayload)) {
      flatQ[k] = Array.isArray(v) ? v.join('、') : v
    }
    if (Object.keys(flatQ).length > 0) active.questionnaire = flatQ
    if (vPayload) active.vitals = vPayload
    if (activeProfile.value && !active.profile_snapshot?.id) {
      active.profile_snapshot = { ...activeProfile.value }
    }

    const bubbleText =
      text ||
      (Object.keys(flatQ).length > 0 || vPayload
        ? '已提交当次预填资料' + (Object.keys(flatQ).length ? `（${Object.keys(flatQ).length} 项问卷` + (vPayload ? ' + 自测体征）' : '）') : '（自测体征）')
        : opts.forceComplete
          ? '跳过后续追问，直接生成准备清单'
          : '已上传资料')

    active.messages = [...(active.messages || []), { id: `tmp_${Date.now()}`, role: 'patient', content: bubbleText }]

    await streamIntakeMessage(
      active.id,
      {
        text,
        questionnaire: Object.keys(qPayload).length ? qPayload : undefined,
        vitals: vPayload,
        visit_type: visitType.value,
        prior_meds: priorMeds.value.trim() || undefined,
        prior_exams: priorExams.value.trim() || undefined,
        ice_concern: iceConcern.value.trim() || undefined,
        profile_id: activeProfile.value?.id,
        force_complete: Boolean(opts.forceComplete),
        attachment_ids: attIds,
        selected_department: dept.value,
      },
      evt => liveSteps.value.push(evt),
      res => {
        if (!session.value) return
        session.value.latest_result = res
        session.value.status = res.status
        session.value.triage_level = res.triage_level || 'GREEN'
        session.value.triage_sublevel = res.triage_sublevel || session.value.triage_sublevel
        session.value.complexity_tier = res.complexity_tier || session.value.complexity_tier
        session.value.adaptive_max_rounds = res.adaptive_max_rounds ?? session.value.adaptive_max_rounds
        session.value.suggested_department = res.suggested_department || session.value.suggested_department
        session.value.followup_round = res.followup_round ?? session.value.followup_round
        followupDraftAnswers.value = {}
        session.value.messages = [
          ...(session.value.messages || []),
          {
            id: `ai_${Date.now()}`,
            role: 'assistant',
            content: res.assistant_message,
            followup_questions: res.followup_questions || [],
          },
        ]
      },
    )
  } catch (err: any) {
    store.showToast(err?.message || '发送失败')
  } finally {
    sending.value = false
  }
}

watch(() => route.params.id, (next, prev) => {
  if (next !== prev && !(typeof next === 'string' && session.value?.id === next)) {
    initView()
  }
})

onMounted(initView)
</script>

<template>
  <div class="min-h-screen bg-[#fcfaf8]">
    <PatientTopbar />

    <div v-if="loadErr" class="max-w-[760px] mx-auto px-4 sm:px-6 py-10">
      <div class="card-mm p-7 text-center">
        <div class="text-[15px] text-[#b42318] mb-4">{{ loadErr }}</div>
        <button type="button" class="btn-mm btn-mm-bark btn-mm-sm" @click="router.push('/patient')">
          返回我的记录
        </button>
      </div>
    </div>

    <div
      v-else
      class="max-w-[1160px] mx-auto px-4 sm:px-6 py-6 pb-14 grid grid-cols-1 lg:grid-cols-[minmax(0,1.52fr)_minmax(280px,0.74fr)] gap-5 items-start"
    >
      <div class="min-w-0">
        <!-- 顶部返回与状态 -->
        <div class="flex flex-wrap items-center justify-between gap-2.5 mb-4">
          <div class="flex items-center gap-2.5 flex-wrap">
            <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm px-2 text-[#755760]" @click="router.push('/patient')">
              <ArrowLeft class="w-3.5 h-3.5" />
              <span>返回我的记录</span>
            </button>
            <span v-if="!isPreStart" class="pill-mm pill-sand">{{ dept }}</span>
            <span v-if="!isPreStart" class="pill-mm pill-sand tabular">第 {{ session?.followup_round ?? 0 }} / {{ maxRoundsDisplay }} 轮 · {{ complexityLabel }}</span>
          </div>

          <div class="flex items-center gap-2 flex-wrap">
            <button
              v-if="session && session.status === 'COMPLETED' && (session.reopen_count || 0) < 2"
              type="button"
              class="btn-mm btn-mm-sm"
              :disabled="sending"
              @click="handleReopenSession"
            >
              补充新情况
            </button>
            <button
              v-if="session && (session.status === 'COMPLETED' || session.status === 'SIGNED' || session.status === 'DEPARTMENT_MISMATCH')"
              type="button"
              class="btn-mm btn-mm-bark btn-mm-sm"
              @click="router.push(`/patient/summary/${session.id}`)"
            >
              {{ session.status === 'SIGNED' ? '查看医生意见' : '查看准备清单' }}
            </button>
          </div>
        </div>

        <div
          v-if="showSwitchDeptCard"
          class="flex flex-wrap items-center justify-between gap-3 p-4 rounded-[20px] bg-[#fcf3e1] border border-[#ebd4a4] text-[#8c5209] mb-4 text-[13.5px]"
        >
          <div>
            <strong>建议改挂「{{ activeSuggestedDept }}」继续预问诊</strong>
            <div class="text-[12.5px] mt-0.5">转科后将保留已填写的健康档案、体征与症状描述，无需重填。</div>
          </div>
          <button type="button" class="btn-mm btn-mm-bark btn-mm-sm" :disabled="sending" @click="handleSwitchDepartment">
            一键改挂「{{ activeSuggestedDept }}」
          </button>
        </div>

        <div
          v-if="isRed"
          class="flex gap-2.5 p-4 rounded-[20px] bg-[#fceeed] border border-[#f0c2be] text-[#b42318] mb-4 text-[13.5px]"
        >
          <AlertCircle class="w-5 h-5 shrink-0 mt-0.5" />
          <div>
            <strong>检测到高危症状或异常生命体征，请立即前往急诊分诊台</strong><br />
            系统已暂停常规追问；若伴随胸痛、呼吸困难或意识改变，请立即求助或拨打 120。
          </div>
        </div>

        <!-- 阶段 1：自动带入档案 [档1] + 选科室 + 自测体征与轻问卷 [表1] + 自由描述 -->
        <template v-if="isPreStart">
          <!-- L1 常驻档案自动带入条 -->
          <div v-if="activeProfile" class="bg-[#f9f4f1] border border-[#f0dfd1] rounded-[20px] p-4 mb-4">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
              <div class="inline-flex items-center gap-2 text-[13.5px] font-medium text-[#28030f]">
                <span class="mono text-[12px] px-1.5 py-0.5 rounded bg-white border border-[#f0dfd1]">档1</span>
                <span>已自动带入健康档案</span>
                <span class="pill-mm" :class="allergySummary(activeProfile).cls">{{ allergySummary(activeProfile).text }}</span>
              </div>
              <button type="button" class="inline-flex items-center min-h-[32px] px-2 -mr-2 border-none bg-transparent text-[12.5px] text-[#755760] hover:text-[#28030f] underline cursor-pointer" @click="router.push('/patient/profile')">
                修改档案
              </button>
            </div>

            <div v-if="profiles.length > 1" class="flex flex-wrap gap-1.5 mb-2">
              <button
                v-for="p in profiles"
                :key="p.id"
                type="button"
                class="px-2.5 py-1 rounded-full text-[12px] border cursor-pointer"
                :class="activeProfile.id === p.id ? 'bg-[#28030f] text-[#f9f4f1] border-[#28030f]' : 'bg-white text-[#755760] border-[#f0dfd1]'"
                @click="selectProfile(p)"
              >
                {{ p.label }}
              </button>
            </div>

            <div class="flex flex-wrap gap-x-4 gap-y-1 text-[13px] text-[#755760]">
              <span>{{ activeProfile.label }}</span>
              <span v-if="activeProfile.sex">{{ activeProfile.sex }}</span>
              <span v-if="activeProfile.age_label">{{ activeProfile.age_label }}</span>
              <span v-if="activeProfile.height_cm || activeProfile.weight_kg" class="tabular">
                {{ activeProfile.height_cm || '—' }}cm / {{ activeProfile.weight_kg || '—' }}kg
                <template v-if="activeProfile.bmi">（BMI {{ activeProfile.bmi }}）</template>
              </span>
              <span v-if="activeProfile.pregnancy_status && activeProfile.pregnancy_status !== '不适用'">{{ activeProfile.pregnancy_status }}</span>
              <span v-if="activeProfile.pmh?.length">既往：{{ activeProfile.pmh.join('、') }}</span>
            </div>
          </div>

          <div v-else class="flex flex-wrap items-center justify-between gap-3 bg-[#fcf3e1] border border-[#ebd4a4] rounded-[18px] px-4 py-3 mb-4 text-[13px] text-[#8c5209]">
            <div class="inline-flex items-center gap-2">
              <FileHeart class="w-4 h-4 shrink-0" />
              <span>尚未建立健康档案（性别、年龄、身高体重、过敏史），填一次后续自动带入。</span>
            </div>
            <button type="button" class="btn-mm btn-mm-sm bg-white" @click="router.push('/patient/profile')">去完善档案</button>
          </div>

          <section class="card-mm p-5 sm:p-6 mb-4">
            <div class="flex flex-wrap items-baseline justify-between gap-2 mb-3">
              <h1 class="text-[22px] sm:text-[24px] font-normal tracking-[-0.02em] m-0">新建预问诊</h1>
              <span class="text-[12.5px] text-[#755760]">以下体征与问卷均选填，没测过可直接留空</span>
            </div>

            <!-- 就诊类型（初诊 / 复诊随访） -->
            <div class="mb-4">
              <div class="text-[13px] font-medium text-[#755760] mb-2">本次就诊类型</div>
              <div class="flex flex-wrap gap-2">
                <button
                  type="button"
                  class="px-3.5 py-1.5 rounded-[12px] text-[13.5px] border cursor-pointer transition"
                  :class="visitType === 'INITIAL' ? 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
                  @click="visitType = 'INITIAL'"
                >
                  初诊（新发症状）
                </button>
                <button
                  type="button"
                  class="px-3.5 py-1.5 rounded-[12px] text-[13.5px] border cursor-pointer transition"
                  :class="visitType === 'FOLLOWUP' ? 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
                  @click="visitType = 'FOLLOWUP'"
                >
                  复诊 / 慢病随访
                </button>
              </div>
            </div>

            <!-- 唯一科室选择 -->
            <div class="mb-5">
              <div class="text-[13px] font-medium text-[#755760] mb-2">拟就诊科室</div>
              <div class="flex flex-wrap gap-2">
                <button
                  v-for="sk in deptOptions"
                  :key="sk"
                  type="button"
                  class="px-3.5 py-2 rounded-[12px] text-[13.5px] border cursor-pointer transition"
                  :class="dept === sk ? 'bg-[#28030f] text-[#f9f4f1] border-[#28030f] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1] hover:border-[#e2cab6]'"
                  @click="selectDept(sk)"
                >
                  {{ sk }}
                </button>
              </div>
            </div>

            <!-- L2 当次自测体征（选填，结构化数值） -->
            <div class="pt-4 border-t border-[#f0dfd1] mb-5">
              <div class="flex flex-wrap items-baseline justify-between gap-2 mb-2.5">
                <div class="inline-flex items-center gap-1.5 text-[14px] font-medium text-[#28030f]">
                  <Activity class="w-4 h-4 text-[#755760]" />
                  <span>当次自测体征（选填）</span>
                </div>
                <span class="text-[12px] text-[#755760]">仅填家里测过的数值，诊室将复测</span>
              </div>

              <div class="grid grid-cols-2 sm:grid-cols-6 gap-2.5">
                <div>
                  <label class="block text-[12px] text-[#755760] mb-1">体温（℃）</label>
                  <input v-model="vitals.temperature_c" type="number" step="0.1" class="input-mm py-1.5 text-[13.5px]" placeholder="36.5" />
                </div>
                <div>
                  <label class="block text-[12px] text-[#755760] mb-1">收缩压（高压）</label>
                  <input v-model="vitals.systolic_bp" type="number" class="input-mm py-1.5 text-[13.5px]" placeholder="120" />
                </div>
                <div>
                  <label class="block text-[12px] text-[#755760] mb-1">舒张压（低压）</label>
                  <input v-model="vitals.diastolic_bp" type="number" class="input-mm py-1.5 text-[13.5px]" placeholder="80" />
                </div>
                <div>
                  <label class="block text-[12px] text-[#755760] mb-1">心率（次/分）</label>
                  <input v-model="vitals.heart_rate" type="number" class="input-mm py-1.5 text-[13.5px]" placeholder="75" />
                </div>
                <div>
                  <label class="block text-[12px] text-[#755760] mb-1">血氧（%）</label>
                  <input v-model="vitals.spo2" type="number" class="input-mm py-1.5 text-[13.5px]" placeholder="98" />
                </div>
                <div>
                  <label class="block text-[12px] text-[#755760] mb-1">血糖（mmol/L）</label>
                  <input v-model="vitals.glucose_mmol" type="number" step="0.1" class="input-mm py-1.5 text-[13.5px]" placeholder="5.6" />
                </div>
              </div>
            </div>

            <!-- L2.5 本次诊疗经过与核心诉求（IMCS-21 实证：58.8% 患者自报已用药，60.1% 必问已做检查） -->
            <div class="pt-4 border-t border-[#f0dfd1] mb-5 space-y-3">
              <div class="text-[14px] font-medium text-[#28030f]">本次已用药 / 已做检查与核心诉求（选填）</div>
              <div>
                <div class="text-[12.5px] text-[#755760] mb-1.5">本次是否吃过药或涂过药膏？</div>
                <div class="flex flex-wrap gap-1.5 mb-1.5">
                  <button
                    v-for="chip in priorMedChips"
                    :key="chip"
                    type="button"
                    class="px-2.5 py-1 rounded-full text-[12.5px] border cursor-pointer transition"
                    :class="priorMeds.includes(chip) ? 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
                    @click="toggleTextChip('meds', chip)"
                  >
                    {{ chip }}
                  </button>
                </div>
                <input v-model="priorMeds" type="text" class="input-mm py-1.5 text-[13.5px]" placeholder="补充具体药名、用了几天及效果（如：布洛芬2天，暂退烧）" />
              </div>
              <div>
                <label class="block text-[12.5px] text-[#755760] mb-1">本次是否已做检查（血常规/彩超/CT/胃肠镜等）</label>
                <input v-model="priorExams" type="text" class="input-mm py-1.5 text-[13.5px]" placeholder="例如：昨天社区查了血常规，可下方直接拍单上传" />
              </div>
              <div>
                <div class="text-[12.5px] text-[#755760] mb-1.5">最担心什么或本次主要想解决什么？（ICE）</div>
                <div class="flex flex-wrap gap-1.5 mb-1.5">
                  <button
                    v-for="chip in iceConcernChips"
                    :key="chip"
                    type="button"
                    class="px-2.5 py-1 rounded-full text-[12.5px] border cursor-pointer transition"
                    :class="iceConcern.includes(chip) ? 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
                    @click="toggleTextChip('ice', chip)"
                  >
                    {{ chip }}
                  </button>
                </div>
                <input v-model="iceConcern" type="text" class="input-mm py-1.5 text-[13.5px]" placeholder="选填，一句话告诉医生你最关心的问题" />
              </div>
            </div>

            <!-- 全选填轻问卷（自动跳过已由档案覆盖的问题） -->
            <div v-if="!skipQuestionnaire && (filteredUniversal.length || currentDeptQuestions.length)" class="space-y-4 pt-4 border-t border-[#f0dfd1]">
              <div class="flex items-center justify-between gap-2">
                <div class="inline-flex items-center gap-1.5 text-[14px] font-medium text-[#28030f]">
                  <Sparkles class="w-4 h-4 text-[#755760]" />
                  <span>快速勾选（已选 {{ selectedAnswerCount }} 项 · 全选填）</span>
                </div>
                <button
                  type="button"
                  class="inline-flex items-center min-h-[32px] px-2 -mr-2 border-none bg-transparent text-[12.5px] text-[#755760] hover:text-[#28030f] underline cursor-pointer"
                  @click="skipQuestionnaire = true"
                >
                  跳过问卷，直接描述
                </button>
              </div>

              <div class="space-y-3">
                <div v-for="item in filteredUniversal" :key="item.key">
                  <div class="text-[13px] text-[#755760] mb-1.5">{{ item.label }}</div>
                  <div class="flex flex-wrap gap-1.5">
                    <button
                      v-for="opt in item.options"
                      :key="opt"
                      type="button"
                      class="px-3 py-1.5 rounded-full text-[13px] border cursor-pointer transition"
                      :class="isOptionSelected(item, opt) ? 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1] hover:bg-[#f9f4f1]'"
                      @click="toggleOption(item, opt)"
                    >
                      {{ opt }}
                    </button>
                  </div>
                </div>
              </div>

              <div v-if="currentDeptQuestions.length" class="pt-3 border-t border-[#f6ece4] space-y-3">
                <div class="text-[12.5px] font-medium text-[#755760]">{{ dept }}补充项（选填）</div>
                <div v-for="item in currentDeptQuestions" :key="`${dept}-${item.key}`">
                  <div class="text-[13px] text-[#755760] mb-1.5">
                    {{ item.label }}
                    <span class="text-[12px] opacity-75 ml-1">{{ item.multi ? '可多选' : '单选' }}</span>
                  </div>
                  <div class="flex flex-wrap gap-1.5">
                    <button
                      v-for="opt in item.options"
                      :key="opt"
                      type="button"
                      class="px-3 py-1.5 rounded-full text-[13px] border cursor-pointer transition"
                      :class="isOptionSelected(item, opt) ? 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1] hover:bg-[#f9f4f1]'"
                      @click="toggleOption(item, opt)"
                    >
                      {{ opt }}
                    </button>
                  </div>
                </div>
              </div>
            </div>

            <div v-else-if="skipQuestionnaire" class="pt-4 border-t border-[#f0dfd1] flex items-center justify-between gap-2 text-[13px] text-[#755760]">
              <span>已跳过快速问卷，请在下方直接描述不适。</span>
              <button type="button" class="border-none bg-transparent text-[#28030f] underline cursor-pointer p-0 text-[13px]" @click="skipQuestionnaire = false">
                展开轻问卷
              </button>
            </div>

            <!-- 自由补充描述与上传 -->
            <div class="pt-5 mt-5 border-t border-[#f0dfd1]">
              <label class="block text-[13px] font-medium text-[#755760] mb-2">
                症状演变与补充描述{{ skipQuestionnaire ? '' : '（选填）' }}
              </label>
              <textarea
                v-model="inputText"
                rows="3"
                class="input-mm mb-3"
                placeholder="例如：昨天下午起前臂外侧有小红疹并轻微发痒，未接触新洗衣液，没有发热…"
              />

              <div v-if="pendingAttachments.length" class="flex flex-wrap gap-1.5 mb-3">
                <span v-for="a in pendingAttachments" :key="a.id" class="pill-mm pill-sun">{{ a.ev_id }} · {{ a.filename }}</span>
              </div>

              <div class="flex flex-wrap items-center justify-between gap-3">
                <div class="flex flex-wrap items-center gap-2">
                  <input ref="skinInput" type="file" accept="image/*" class="hidden" @change="e => onUpload(e, 'skin_photo')" />
                  <input ref="labInput" type="file" accept="image/*" class="hidden" @change="e => onUpload(e, 'lab_report')" />
                  <button type="button" class="btn-mm btn-mm-sm" @click="skinInput?.click()">
                    <Camera class="w-3.5 h-3.5" />
                    <span>患处照片</span>
                  </button>
                  <button type="button" class="btn-mm btn-mm-sm" @click="labInput?.click()">
                    <FileScan class="w-3.5 h-3.5" />
                    <span>化验 / 检查单</span>
                  </button>
                </div>

                <button type="button" class="btn-mm btn-mm-sun" :disabled="!canStart" @click="submitTurn({ includeQuestionnaire: true })">
                  {{ sending ? '正在分析…' : '开始智能预问诊' }}
                </button>
              </div>
            </div>
          </section>
        </template>

        <!-- 阶段 2：Agent Loop 对话与追问 -->
        <template v-else>
          <div v-if="snapshotProfile" class="bg-[#f9f4f1] border border-[#f0dfd1] rounded-[16px] mb-2.5 overflow-hidden">
            <button type="button" class="w-full px-4 py-2.5 flex items-center justify-between gap-2 border-none bg-transparent text-[13px] text-[#28030f] cursor-pointer" @click="showSubmittedProfile = !showSubmittedProfile">
              <span class="inline-flex items-center gap-2">
                <span class="mono text-[12px] px-1.5 py-0.5 rounded bg-white border border-[#f0dfd1]">档1</span>
                <span>{{ snapshotProfile.label || '本人' }} · {{ snapshotProfile.sex || '—' }} · {{ snapshotProfile.age_label || '—' }}</span>
                <span class="pill-mm" :class="allergySummary(snapshotProfile).cls">{{ allergySummary(snapshotProfile).text }}</span>
              </span>
              <ChevronDown class="w-4 h-4 text-[#755760] transition-transform" :class="showSubmittedProfile ? 'rotate-180' : ''" />
            </button>
            <div v-if="showSubmittedProfile" class="px-4 pb-3 flex flex-wrap gap-2 text-[12.5px] text-[#755760]">
              <span v-if="snapshotProfile.height_cm || snapshotProfile.weight_kg">{{ snapshotProfile.height_cm }}cm / {{ snapshotProfile.weight_kg }}kg (BMI {{ snapshotProfile.bmi ?? '—' }})</span>
              <span v-if="snapshotProfile.pmh?.length">既往史：{{ snapshotProfile.pmh.join('、') }}</span>
              <span v-if="snapshotProfile.medications?.length">长期用药：{{ snapshotProfile.medications.map(m => m.name).join('、') }}</span>
            </div>
          </div>

          <div v-if="submittedQEntries.length" class="bg-[#f9f4f1] border border-[#f0dfd1] rounded-[16px] mb-3.5 overflow-hidden">
            <button type="button" class="w-full px-4 py-2.5 flex items-center justify-between gap-2 border-none bg-transparent text-[13px] text-[#28030f] cursor-pointer" @click="showSubmittedQ = !showSubmittedQ">
              <span class="inline-flex items-center gap-2">
                <span class="mono text-[12px] px-1.5 py-0.5 rounded bg-white border border-[#f0dfd1]">表1</span>
                <span>已提交当次问卷（{{ submittedQEntries.length }} 项）</span>
              </span>
              <ChevronDown class="w-4 h-4 text-[#755760] transition-transform" :class="showSubmittedQ ? 'rotate-180' : ''" />
            </button>
            <div v-if="showSubmittedQ" class="px-4 pb-3 flex flex-wrap gap-1.5">
              <span v-for="[k, v] in submittedQEntries" :key="k" class="px-2.5 py-1 rounded-[10px] bg-white border border-[#f0dfd1] text-[12.5px] text-[#28030f]">
                <span class="text-[#755760]">{{ k }}：</span>{{ v }}
              </span>
            </div>
          </div>

          <div
            v-for="(m, idx) in messages"
            :key="m.id"
            class="p-4 rounded-[20px] mb-3 text-[14.5px] leading-[1.6]"
            :class="m.role === 'patient' ? 'bg-[#f6ece4] text-[#28030f]' : 'bg-white border border-[#f0dfd1] text-[#28030f]'"
          >
            <div class="text-[12px] text-[#755760] mb-1">{{ m.role === 'patient' ? '我' : 'MedMind 助手' }}</div>
            <div>{{ m.content }}</div>

            <div v-if="m.followup_questions?.length" class="mt-3 flex flex-col gap-3">
              <div v-for="(q, qi) in m.followup_questions" :key="qi">
                <div
                  class="text-[13.5px]"
                  :class="idx === messages.length - 1 && session?.status === 'NEED_FOLLOWUP' ? 'font-medium mb-2 text-[#28030f]' : 'text-[#755760]'"
                >
                  {{ q.question }}
                </div>
                <div
                  v-if="idx === messages.length - 1 && session?.status === 'NEED_FOLLOWUP' && q.options?.length"
                  class="grid grid-cols-1 sm:grid-cols-2 gap-2"
                >
                  <button
                    v-for="opt in q.options"
                    :key="opt"
                    type="button"
                    class="px-3 py-2 rounded-[12px] border text-[13px] text-left cursor-pointer transition"
                    :class="followupDraftAnswers[q.slot] === opt ? 'bg-[#fbf582] border-[#e6dc55] font-medium text-[#28030f]' : 'border-[#f0dfd1] bg-[#fcfaf8] hover:bg-[#fbf582] hover:border-[#e6dc55]'"
                    :disabled="sending"
                    @click="selectFollowupOption(q.slot, opt, m.followup_questions.length)"
                  >
                    {{ opt }}
                  </button>
                </div>
              </div>
              <div
                v-if="idx === messages.length - 1 && session?.status === 'NEED_FOLLOWUP' && m.followup_questions.length >= 2"
                class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[#f6ece4]"
              >
                <span class="text-[12.5px] text-[#755760]">可分别勾选多题答案，也可在下方输入框补充后统一提交</span>
                <button
                  type="button"
                  class="btn-mm btn-mm-sun btn-mm-sm"
                  :disabled="sending || (!hasDraftFollowupAnswers && !inputText.trim())"
                  @click="submitBatchedFollowup(m.followup_questions)"
                >
                  提交本轮回答
                </button>
              </div>
            </div>
          </div>

          <div v-if="liveSteps.length" class="bg-[#f9f4f1] rounded-[16px] px-4 py-3 mb-3 text-[12.5px] text-[#755760]">
            <div v-for="(st, i) in liveSteps" :key="i" class="flex justify-between gap-3 py-0.5">
              <span>{{ NODE_LABELS[st.node] || st.node }} · {{ st.status }}</span>
              <span class="tabular">{{ st.elapsed_ms }} ms</span>
            </div>
          </div>

          <div class="card-mm p-3.5 sm:p-4">
            <div class="flex flex-wrap items-center gap-2 mb-2.5">
              <input ref="skinInput" type="file" accept="image/*" class="hidden" @change="e => onUpload(e, 'skin_photo')" />
              <input ref="labInput" type="file" accept="image/*" class="hidden" @change="e => onUpload(e, 'lab_report')" />
              <button type="button" class="btn-mm btn-mm-sm" @click="skinInput?.click()">
                <Camera class="w-3.5 h-3.5" />
                <span>患处照片</span>
              </button>
              <button type="button" class="btn-mm btn-mm-sm" @click="labInput?.click()">
                <FileScan class="w-3.5 h-3.5" />
                <span>化验 / 检查单</span>
              </button>
              <button
                v-if="session?.status === 'NEED_FOLLOWUP'"
                type="button"
                class="btn-mm btn-mm-ghost btn-mm-sm ml-auto text-[#755760] hover:text-[#28030f]"
                :disabled="sending"
                @click="submitTurn({ forceComplete: true })"
              >
                跳过追问，直接生成清单
              </button>
            </div>

            <div v-if="pendingAttachments.length" class="flex flex-wrap gap-1.5 mb-2.5">
              <span v-for="a in pendingAttachments" :key="a.id" class="pill-mm pill-sun">{{ a.ev_id }} · {{ a.filename }}</span>
            </div>

            <form class="flex gap-2" @submit.prevent="submitTurn()">
              <input v-model="inputText" class="input-mm" placeholder="回答上方问题，或继续补充其他症状…" />
              <button type="submit" class="btn-mm btn-mm-sun" :disabled="sending">{{ sending ? '处理中…' : '发送' }}</button>
            </form>
          </div>
        </template>
      </div>

      <!-- 右侧：信息收集进度 -->
      <aside class="card-sand p-5 flex flex-col gap-4 lg:sticky lg:top-20">
        <div class="flex items-center justify-between gap-2">
          <strong>信息收集进度</strong>
          <span class="pill-mm" :class="triageBadge.cls">{{ triageBadge.text }}</span>
        </div>

        <div v-if="coverageList.length">
          <div class="flex items-baseline justify-between text-[12.5px] text-[#755760] mb-1.5">
            <span>{{ dept }}核心要点</span>
            <span class="tabular font-medium text-[#28030f]">{{ filledCount }} / {{ coverageList.length }} 项</span>
          </div>
          <div class="h-2 rounded-full bg-[#f0dfd1] overflow-hidden">
            <div class="h-full rounded-full bg-[#407648] transition-all duration-300" :style="{ width: `${coveragePct}%` }" />
          </div>
        </div>

        <div class="flex flex-col gap-2.5 text-[13px]">
          <div
            v-for="item in coverageList"
            :key="item.slot"
            class="flex items-start gap-2 pb-2 border-b border-[#f0dfd1] last:border-none last:pb-0"
          >
            <CheckCircle2 v-if="item.filled" class="w-4 h-4 text-[#2b6433] shrink-0 mt-0.5" />
            <CircleDashed v-else class="w-4 h-4 text-[#b5a3a8] shrink-0 mt-0.5" />
            <div class="min-w-0 flex-1">
              <div class="flex items-center justify-between gap-2">
                <span :class="item.filled ? 'text-[#28030f] font-medium' : 'text-[#755760]'">{{ item.slot }}</span>
                <span
                  class="text-[12px] px-1.5 py-0.5 rounded shrink-0"
                  :class="item.filled ? 'bg-[#eef5ef] text-[#2b6433]' : 'bg-[#f6ece4] text-[#755760]'"
                >
                  {{ sourceLabel(item.source) }}
                </span>
              </div>
              <div v-if="item.value" class="text-[12px] text-[#755760] truncate mt-0.5">{{ item.value }}</div>
            </div>
          </div>
        </div>

        <div class="text-[12px] text-[#755760] border-t border-[#f0dfd1] pt-3 leading-[1.6]">
          档案与问卷已覆盖的信息不会重复追问；系统仅作信息整理，不提供诊断或用药建议。
        </div>
      </aside>
    </div>
  </div>
</template>
