<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { AlertTriangle, ArrowLeft, Copy, ShieldCheck, X } from 'lucide-vue-next'
import { ApiError, apiFetch, fetchAttachmentObjectUrl, submitDoctorFeedback, type FeedbackCategory, type PatientProfile, type SessionSummary } from '../api'
import { useAppStore } from '../stores/app'
import DoctorShell from '../components/DoctorShell.vue'

const route = useRoute()
const router = useRouter()
const store = useAppStore()

const session = ref<SessionSummary | null>(null)
const planText = ref('')
const activeRef = ref('')
const mobilePane = ref<'soap' | 'ev'>('soap')
const loadErr = ref('')
const attachmentUrls = ref<Record<string, string>>({})
const lightboxUrl = ref('')
const feedbackCategory = ref<FeedbackCategory>('good_draft')
const feedbackNote = ref('')
const feedbackOpen = ref(false)
const feedbackSubmitting = ref(false)

const FEEDBACK_OPTIONS: { value: FeedbackCategory; label: string }[] = [
  { value: 'good_draft', label: '草稿准确' },
  { value: 'missed_question', label: '漏问关键项' },
  { value: 'wrong_triage', label: '分诊有偏差' },
  { value: 'wrong_dept', label: '推荐错科' },
  { value: 'hallucination', label: '疑似无依据表述' },
]

const SUBLEVEL_LABELS: Record<string, string> = {
  RED_IMMEDIATE: 'ESI-1/2 立即急诊',
  YELLOW_SPECIALTY_URGENT: '专科急症绿通',
  YELLOW_PRIORITY: '优先诊室关注',
  GREEN_ROUTINE: '常规普通门诊',
}

async function handleSubmitFeedback() {
  if (!session.value || feedbackSubmitting.value) return
  feedbackSubmitting.value = true
  try {
    await submitDoctorFeedback(session.value.id, feedbackCategory.value, feedbackNote.value)
    feedbackNote.value = ''
    feedbackOpen.value = false
    store.showToast('感谢质控反馈，已脱敏归档')
  } catch (err: any) {
    store.showToast(err?.message || '反馈提交失败')
  } finally {
    feedbackSubmitting.value = false
  }
}

const evidences = computed<any[]>(() => session.value?.latest_result?.evidences || [])
const verification = computed<any>(() => session.value?.latest_result?.verification || null)
const soap = computed(() => ({
  chief_complaint: '',
  subjective: [],
  pertinent_negatives: [],
  treatment_history: [],
  history_summary: [],
  ice_concern: '',
  objective: [],
  assessment_hints: [],
  missing_info: [],
  ...(session.value?.latest_result?.soap || {}),
}))

const profile = computed<Partial<PatientProfile> | null>(() => {
  const sn = session.value?.profile_snapshot
  return sn && Object.keys(sn).length ? sn : null
})

const allergyBadge = computed(() => {
  const pf = profile.value
  if (!pf || pf.allergy_status === 'UNKNOWN') return { cls: 'pill-warn', text: '过敏史：待核实' }
  if (pf.allergy_status === 'DENIED') return { cls: 'pill-ok', text: '过敏史：否认已知过敏' }
  const txt = (pf.allergies || [])
    .map(a => `${a.substance}${a.reaction ? `（${a.reaction}）` : ''}`)
    .filter(Boolean)
    .join('、')
  return { cls: 'pill-crit', text: `过敏：${txt || '有明确过敏史'}` }
})

const triageLabel = computed(() => {
  const lv = session.value?.triage_level || 'GREEN'
  if (lv === 'RED') return { cls: 'pill-crit', text: '急危红旗' }
  if (lv === 'YELLOW') return { cls: 'pill-warn', text: '优先关注' }
  return { cls: 'pill-ok', text: '常规候诊' }
})

const verificationIssues = computed<string[]>(() => {
  const v = verification.value
  if (!v) return []
  return [...(v.issues || []), ...(v.warnings || [])].filter((x, i, arr) => x && arr.indexOf(x) === i)
})

const soapSections = computed(() => [
  { key: 'S', title: 'S · 现病史（HPI）', items: soap.value.subjective || [] },
  { key: 'N', title: '已否认的阴性症状', items: soap.value.pertinent_negatives || [] },
  { key: 'T', title: '本次诊疗经过（已用药 / 已做检查）', items: soap.value.treatment_history || [] },
  { key: 'H', title: '既往史 / 过敏史 / 长期用药', items: soap.value.history_summary || [] },
  { key: 'O', title: 'O · 自测体征与辅助检查', items: soap.value.objective || [] },
  { key: 'A', title: 'A · 临床风险关注与面诊核查（非诊断）', items: soap.value.assessment_hints || [] },
])

function clearAttachmentUrls() {
  for (const u of Object.values(attachmentUrls.value)) {
    URL.revokeObjectURL(u)
  }
  attachmentUrls.value = {}
}

async function preloadAttachments(sess: SessionSummary) {
  clearAttachmentUrls()
  const atts = sess.attachments || []
  await Promise.all(
    atts.map(async a => {
      try {
        attachmentUrls.value[a.ev_id] = await fetchAttachmentObjectUrl(a.url)
      } catch {
        // 鉴权/文件异常时静默保留文本证据
      }
    }),
  )
}

async function load() {
  loadErr.value = ''
  try {
    let targetId = route.params.id as string | undefined
    if (!targetId) {
      const q = await apiFetch<{ items: SessionSummary[] }>('/api/doctor/queue')
      if (!q.items.length) return
      targetId = q.items[0].id
      router.replace(`/doctor/workbench/${targetId}`)
    }
    const sess = await apiFetch<SessionSummary>(`/api/sessions/${targetId}`)
    session.value = sess
    planText.value = sess.doctor_plan || ''
    await preloadAttachments(sess)
  } catch (err: any) {
    if (err instanceof ApiError && err.status === 401) return
    loadErr.value = err?.message || '病例加载失败'
  }
}

function locateEvidence(refId: string) {
  activeRef.value = refId
  if (window.innerWidth < 1024) mobilePane.value = 'ev'
  requestAnimationFrame(() => {
    document.getElementById(`ev-${refId}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  })
}

async function copyMedicalRecord() {
  if (!session.value) return
  const pf = profile.value
  const vTag = session.value.visit_type === 'FOLLOWUP' ? '复诊/随访' : '初诊'
  const lines: string[] = [
    `【预问诊结构化草稿】${session.value.code} · ${session.value.selected_department} · ${vTag} · ${triageLabel.value.text}`,
    `患者信息：${session.value.patient_label}` +
      (pf ? ` | ${pf.sex || '性别未填'} | ${pf.age_label || '年龄未填'} | ${pf.height_cm || '—'}cm/${pf.weight_kg || '—'}kg${pf.bmi ? ` (BMI ${pf.bmi})` : ''}` : ''),
    allergyBadge.value.text,
  ]
  if (pf?.pregnancy_status && pf.pregnancy_status !== '不适用') lines.push(`妊娠/哺乳：${pf.pregnancy_status}`)
  if (soap.value.chief_complaint) lines.push(`主诉：${soap.value.chief_complaint}`)
  if (soap.value.ice_concern) lines.push(`患者核心诉求（ICE）：${soap.value.ice_concern}`)
  for (const sec of soapSections.value) {
    if (!sec.items.length) continue
    lines.push(`${sec.title}：` + sec.items.map((x: any) => x.text).join('；'))
  }
  if (soap.value.missing_info?.length) lines.push(`待核实：${soap.value.missing_info.join('、')}`)
  lines.push(`P · 医疗建议：${planText.value.trim() || '（待接诊医生填写）'}`)
  try {
    await navigator.clipboard.writeText(lines.join('\n'))
    store.showToast('已复制标准纯文本门诊病历草稿')
  } catch {
    store.showToast('复制失败，请检查浏览器剪贴板权限')
  }
}

async function signNote() {
  if (!session.value) return
  if (!planText.value.trim()) {
    store.showToast('请先填写 Plan 医疗建议后再签署')
    return
  }
  try {
    const updated = await apiFetch<SessionSummary>(`/api/doctor/sessions/${session.value.id}/sign`, {
      method: 'POST',
      body: JSON.stringify({ plan: planText.value }),
    })
    session.value.status = updated.status
    session.value.doctor_plan = updated.doctor_plan
    store.showToast('已由医生审核并签署')
  } catch (err: any) {
    store.showToast(err?.message || '签署失败')
  }
}

async function toggleFlag() {
  if (!session.value) return
  const res = await apiFetch<{ flagged_review: boolean }>(`/api/doctor/sessions/${session.value.id}/flag`, { method: 'POST' })
  session.value.flagged_review = res.flagged_review
  store.showToast(res.flagged_review ? '已标记待复核' : '已取消标记')
}

onMounted(load)
onBeforeUnmount(clearAttachmentUrls)
</script>

<template>
  <DoctorShell>
    <div v-if="loadErr" class="card-mm p-7 max-w-[460px] text-[#b42318]">
      {{ loadErr }}
    </div>

    <div v-else-if="!session" class="card-mm p-8 text-[#755760]">
      暂无待审核病例，可先在患者端发起一次预问诊。
    </div>

    <template v-else>
      <div class="flex flex-wrap items-center justify-between gap-2.5 mb-3">
        <div class="flex flex-wrap items-center gap-2">
          <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm px-2 text-[#755760]" @click="router.push('/doctor/queue')">
            <ArrowLeft class="w-3.5 h-3.5" />
            <span>返回队列</span>
          </button>
          <strong class="text-[18px]">{{ session.patient_label }}</strong>
          <span class="mono text-[12px] text-[#755760]">{{ session.code }} · {{ session.selected_department }}</span>
          <span class="pill-mm pill-sand">{{ session.visit_type === 'FOLLOWUP' ? '复诊随访' : '初诊' }}</span>
          <span class="pill-mm" :class="triageLabel.cls">{{ triageLabel.text }}</span>
          <span v-if="session.triage_sublevel" class="pill-mm pill-sand text-[12px]">{{ SUBLEVEL_LABELS[session.triage_sublevel] || session.triage_sublevel }}</span>
        </div>

        <button type="button" class="btn-mm btn-mm-sm" @click="copyMedicalRecord">
          <Copy class="w-3.5 h-3.5" />
          <span>复制门诊病历</span>
        </button>
      </div>

      <!-- 患者安全摘要条 -->
      <section class="bg-[#f9f4f1] border border-[#f0dfd1] rounded-[20px] px-4 sm:px-5 py-3.5 mb-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-[13px]">
        <template v-if="profile">
          <span class="font-medium text-[#28030f]">{{ profile.relation || '本人' }} · {{ profile.sex || '性别未填' }} · {{ profile.age_label || '年龄未填' }}</span>
          <span v-if="profile.height_cm || profile.weight_kg" class="tabular text-[#755760]">
            {{ profile.height_cm || '—' }} cm / {{ profile.weight_kg || '—' }} kg
            <template v-if="profile.bmi">（BMI {{ profile.bmi }}）</template>
          </span>
          <span v-if="profile.pregnancy_status && profile.pregnancy_status !== '不适用'" class="pill-mm" :class="profile.pregnancy_status === '妊娠期' || profile.pregnancy_status === '哺乳期' ? 'pill-crit' : 'pill-sand'">
            {{ profile.pregnancy_status }}
          </span>
        </template>
        <span v-else class="text-[#8c5209] inline-flex items-center gap-1.5">
          <AlertTriangle class="w-3.5 h-3.5" />患者尚未建立基础健康档案（性别/年龄/身高体重缺失）
        </span>

        <span class="pill-mm" :class="allergyBadge.cls">
          <ShieldCheck v-if="profile?.allergy_status === 'DENIED'" class="w-3.5 h-3.5" />
          {{ allergyBadge.text }}
        </span>

        <span v-if="profile?.medications?.length" class="text-[#28030f]">
          <span class="text-[#755760]">长期用药：</span>{{ profile.medications.map(m => `${m.name}${m.dose_note ? `(${m.dose_note})` : ''}`).join('、') }}
        </span>
      </section>

      <!-- 核查/拦截透明提醒条（解决“看到 [已拦截越界表述] 不知道原因”痛点） -->
      <section
        v-if="session.flagged_review || verificationIssues.length"
        class="bg-[#fcf3e1] border border-[#ebd4a4] rounded-[18px] px-4 py-3 mb-4 text-[13px] text-[#8c5209]"
      >
        <div class="inline-flex items-center gap-1.5 font-medium mb-1">
          <AlertTriangle class="w-4 h-4 shrink-0" />
          <span>人工核实提醒</span>
        </div>
        <div v-if="verificationIssues.length" class="flex flex-wrap gap-1.5 mt-1">
          <span v-for="(iss, idx) in verificationIssues" :key="idx" class="px-2.5 py-0.5 rounded-full bg-white text-[12px]">
            {{ iss }}
          </span>
        </div>
        <div v-else class="text-[12.5px]">该病例已标记待重点核实，请结合左侧原始证据与上传图片人工确认。</div>
      </section>

      <div class="flex lg:hidden bg-[#f9f4f1] p-1.5 rounded-[16px] gap-1 mb-4">
        <button type="button" class="flex-1 py-2 rounded-[12px] text-[13.5px] font-medium border-none cursor-pointer" :class="mobilePane === 'soap' ? 'bg-[#28030f] text-[#f9f4f1]' : 'bg-transparent text-[#755760]'" @click="mobilePane = 'soap'">门诊简报</button>
        <button type="button" class="flex-1 py-2 rounded-[12px] text-[13.5px] font-medium border-none cursor-pointer" :class="mobilePane === 'ev' ? 'bg-[#28030f] text-[#f9f4f1]' : 'bg-transparent text-[#755760]'" @click="mobilePane = 'ev'">原始证据</button>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)] gap-4 items-start">
        <!-- 左侧：五层原始证据溯源（含鉴权原图直显与点击放大） -->
        <div :class="mobilePane !== 'ev' ? 'hidden lg:block' : ''">
          <div class="text-[12px] text-[#755760] mb-2">档案、问卷/体征、诊疗经过、口述原话、图像与检验报告</div>
          <div v-if="evidences.length === 0" class="card-sand p-5 text-[13.5px] text-[#755760]">暂无证据条目。</div>
          <div
            v-for="ev in evidences"
            :id="`ev-${ev.id}`"
            :key="ev.id"
            class="border rounded-[20px] p-4 mb-3 transition"
            :class="activeRef === ev.id ? 'bg-[#fefce0] border-[#d6c83b]' : 'bg-white border-[#f0dfd1]'"
          >
            <div class="flex justify-between items-center mb-1.5">
              <span class="mono text-[12px] px-2 py-0.5 rounded-[6px] bg-[#f6ece4] text-[#28030f]">{{ ev.id }}</span>
              <span class="text-[12px] text-[#755760]">{{ ev.label }}</span>
            </div>

            <!-- 上传患处照 / 化验单原图预览（鉴权 Blob URL） -->
            <div v-if="attachmentUrls[ev.id]" class="mb-2">
              <img
                :src="attachmentUrls[ev.id]"
                :alt="ev.label"
                class="w-full max-h-[240px] object-contain rounded-[12px] bg-[#fcfaf8] border border-[#f0dfd1] cursor-zoom-in"
                @click="lightboxUrl = attachmentUrls[ev.id]"
              />
            </div>

            <div v-if="ev.kind === 'questionnaire' || ev.kind === 'profile' || ev.kind === 'treatment_history'" class="flex flex-wrap gap-1.5 mt-1">
              <span
                v-for="(seg, si) in String(ev.content || '').split('；').filter(Boolean)"
                :key="si"
                class="px-2.5 py-1 rounded-[10px] bg-[#f9f4f1] border border-[#f0dfd1] text-[12.5px] text-[#28030f]"
              >
                {{ seg }}
              </span>
            </div>
            <div v-else class="text-[13.5px] leading-[1.6]">{{ ev.content }}</div>

            <table v-if="ev.lab_rows?.length" class="data-table mt-2 text-[12.5px]">
              <thead><tr><th>项目</th><th>结果</th><th>参考</th><th>状态</th></tr></thead>
              <tbody>
                <tr v-for="(r, ri) in ev.lab_rows" :key="ri">
                  <td>{{ r.name }}</td>
                  <td class="tabular font-semibold">{{ r.value }} {{ r.unit }}</td>
                  <td class="tabular text-[#755760]">{{ r.reference }}</td>
                  <td><span class="pill-mm" :class="r.flag === '正常' ? 'pill-ok' : 'pill-warn'">{{ r.flag }}</span></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- 右侧：完整门诊预问诊简报 -->
        <div class="card-mm p-5 sm:p-6" :class="mobilePane !== 'soap' ? 'hidden lg:block' : ''">
          <div class="flex items-baseline justify-between mb-3">
            <strong class="text-[16px]">门诊预问诊简报</strong>
            <span class="text-[12px] text-[#755760]">点击引用编号定位原文</span>
          </div>

          <div v-if="soap.chief_complaint" class="bg-[#f9f4f1] rounded-[14px] px-4 py-2.5 mb-3 text-[14px]">
            <span class="text-[#755760] text-[12px] mr-2">主诉</span>
            <strong class="font-medium text-[#28030f]">{{ soap.chief_complaint }}</strong>
          </div>

          <div v-if="soap.ice_concern" class="bg-[#fcfaf8] border border-[#f0dfd1] rounded-[14px] px-4 py-2 mb-4 text-[13.5px]">
            <span class="text-[#755760] text-[12px] mr-2">患者核心诉求（ICE）</span>
            <span class="text-[#28030f]">{{ soap.ice_concern }}</span>
          </div>

          <div v-for="sec in soapSections" :key="sec.key" class="mb-4">
            <div class="text-[12px] font-semibold text-[#755760] mb-1.5">{{ sec.title }}</div>
            <div v-if="!sec.items?.length" class="text-[13px] text-[#755760] px-2 py-1">暂无记录 / 待面诊补充</div>
            <div
              v-for="(line, li) in sec.items"
              :key="li"
              class="px-2.5 py-2 rounded-[12px] text-[14px] leading-[1.55] mb-1 cursor-pointer hover:bg-[#f9f4f1]"
              @click="line.evidence_refs?.[0] && locateEvidence(line.evidence_refs[0])"
            >
              <span>{{ line.text }}</span>
              <span v-for="refId in (line.evidence_refs || [])" :key="refId" class="mono text-[12px] px-1.5 py-0.5 rounded-[5px] bg-[#f6ece4] text-[#28030f] ml-1.5 whitespace-nowrap">{{ refId }}</span>
              <span v-if="line.origin === 'system_safety'" class="text-[12px] px-1.5 py-0.5 rounded-[5px] bg-[#fceeed] text-[#b42318] ml-1.5 whitespace-nowrap">安全规则</span>
              <span v-if="line.missing" class="text-[12px] px-1.5 py-0.5 rounded-[5px] bg-[#fcf3e1] text-[#8c5209] ml-1.5 whitespace-nowrap">待核实</span>
            </div>
          </div>

          <div v-if="soap.missing_info?.length" class="bg-[#fcf3e1] rounded-[14px] px-4 py-3 mb-4">
            <div class="text-[12px] font-semibold text-[#8c5209] mb-1">待面诊核实项</div>
            <div class="flex flex-wrap gap-1.5">
              <span v-for="(mi, idx) in soap.missing_info" :key="idx" class="px-2.5 py-0.5 rounded-full bg-white text-[12px] text-[#8c5209]">
                {{ mi }}
              </span>
            </div>
          </div>

          <div class="pt-4 mt-4 border-t border-[#f6ece4]">
            <div class="flex items-center justify-between mb-2">
              <strong class="text-[13.5px]">P · 医疗建议（Plan）</strong>
              <span class="pill-mm pill-sun">留白 · 仅医生填写</span>
            </div>
            <textarea v-model="planText" class="input-mm" rows="3" placeholder="填写检查、诊断及处置建议…" />
          </div>

          <div class="flex flex-wrap justify-between items-center gap-2 mt-4">
            <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm text-[#755760]" @click="feedbackOpen = !feedbackOpen">
              质控反馈
            </button>
            <div class="flex flex-wrap gap-2">
              <button type="button" class="btn-mm btn-mm-sm" @click="toggleFlag">{{ session.flagged_review ? '取消复核标记' : '标记待核实' }}</button>
              <button type="button" class="btn-mm btn-mm-bark btn-mm-sm" @click="signNote">审核并签署</button>
            </div>
          </div>

          <div v-if="feedbackOpen" class="mt-3 p-3.5 rounded-[14px] bg-[#f9f4f1] border border-[#f0dfd1] space-y-2.5">
            <div class="text-[12.5px] font-medium text-[#28030f]">标注草稿质量（脱敏回流评测集）</div>
            <div class="flex flex-wrap gap-1.5">
              <button
                v-for="opt in FEEDBACK_OPTIONS"
                :key="opt.value"
                type="button"
                class="px-2.5 py-1 rounded-full text-[12px] border cursor-pointer"
                :class="feedbackCategory === opt.value ? 'bg-[#28030f] text-[#f9f4f1] border-[#28030f]' : 'bg-white text-[#28030f] border-[#f0dfd1]'"
                @click="feedbackCategory = opt.value"
              >
                {{ opt.label }}
              </button>
            </div>
            <input v-model="feedbackNote" type="text" class="input-mm py-1.5 text-[13px]" placeholder="补充漏问项或改进建议（选填）" />
            <div class="flex justify-end gap-2">
              <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm" @click="feedbackOpen = false">取消</button>
              <button type="button" class="btn-mm btn-mm-bark btn-mm-sm" :disabled="feedbackSubmitting" @click="handleSubmitFeedback">提交反馈</button>
            </div>
          </div>
        </div>
      </div>

      <!-- 原图放大灯箱 -->
      <div
        v-if="lightboxUrl"
        class="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4"
        @click.self="lightboxUrl = ''"
      >
        <button
          type="button"
          class="absolute top-4 right-4 w-9 h-9 rounded-full bg-white/90 text-[#28030f] border-none flex items-center justify-center cursor-pointer"
          aria-label="关闭大图"
          @click="lightboxUrl = ''"
        >
          <X class="w-4 h-4" />
        </button>
        <img :src="lightboxUrl" alt="患处或报告放大预览" class="max-w-full max-h-[88vh] rounded-[16px] bg-white" />
      </div>
    </template>
  </DoctorShell>
</template>
