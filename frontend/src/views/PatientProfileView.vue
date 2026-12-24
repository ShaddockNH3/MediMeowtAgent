<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowLeft, Plus, ShieldCheck, Trash2 } from 'lucide-vue-next'
import { ApiError, apiFetch, type AllergyItem, type MedicationItem, type PatientProfile } from '../api'
import { useAppStore } from '../stores/app'
import PatientTopbar from '../components/PatientTopbar.vue'

const router = useRouter()
const store = useAppStore()

const profiles = ref<PatientProfile[]>([])
const activeId = ref<string>('new')
const saving = ref(false)
const confirmDelete = ref(false)

const form = ref({
  relation: '本人',
  label: '本人',
  sex: '',
  birth_date: '',
  height_cm: '',
  weight_kg: '',
  pregnancy_status: '不适用',
  allergy_status: 'UNKNOWN' as 'UNKNOWN' | 'DENIED' | 'PRESENT',
  allergies: [] as AllergyItem[],
  pmh: [] as string[],
  medications: [] as MedicationItem[],
  family_history: '',
  smoking_alcohol: '',
  is_default: true,
})

const customPmh = ref('')
const pmhOptions = ['高血压', '糖尿病', '哮喘', '过敏性鼻炎', '高血脂', '心脏病', '肝肾功能异常', '既往手术史']
const allergySuggestions = ['青霉素', '头孢类', '磺胺类', '阿司匹林', '海鲜', '花生/坚果', '花粉/尘螨']

const liveBmi = computed(() => {
  const h = parseFloat(form.value.height_cm)
  const w = parseFloat(form.value.weight_kg)
  if (!h || !w || h <= 30 || h > 250 || w <= 0 || w > 350) return null
  return (w / ((h / 100) ** 2)).toFixed(1)
})

const showPregnancy = computed(() => form.value.sex === '女' && form.value.relation !== '儿童')

function loadIntoForm(p: PatientProfile | null) {
  confirmDelete.value = false
  if (!p) {
    activeId.value = 'new'
    form.value = {
      relation: profiles.value.length ? '儿童' : '本人',
      label: profiles.value.length ? '' : '本人',
      sex: '',
      birth_date: '',
      height_cm: '',
      weight_kg: '',
      pregnancy_status: '不适用',
      allergy_status: 'UNKNOWN',
      allergies: [],
      pmh: [],
      medications: [],
      family_history: '',
      smoking_alcohol: '',
      is_default: profiles.value.length === 0,
    }
    return
  }
  activeId.value = p.id
  form.value = {
    relation: p.relation || '本人',
    label: p.label || p.relation || '本人',
    sex: p.sex || '',
    birth_date: p.birth_date || '',
    height_cm: p.height_cm || '',
    weight_kg: p.weight_kg || '',
    pregnancy_status: p.pregnancy_status || '不适用',
    allergy_status: p.allergy_status || 'UNKNOWN',
    allergies: (p.allergies || []).map(a => ({ ...a })),
    pmh: [...(p.pmh || [])],
    medications: (p.medications || []).map(m => ({ ...m })),
    family_history: p.family_history || '',
    smoking_alcohol: p.smoking_alcohol || '',
    is_default: p.is_default,
  }
}

async function fetchProfiles() {
  try {
    const data = await apiFetch<{ items: PatientProfile[] }>('/api/profiles')
    profiles.value = data.items
    if (data.items.length > 0) {
      const target = data.items.find(x => x.id === activeId.value) || data.items[0]
      loadIntoForm(target)
    } else {
      loadIntoForm(null)
    }
  } catch (err: any) {
    if (err instanceof ApiError && err.status === 401) return
    store.showToast(err?.message || '档案加载失败')
  }
}

function togglePmh(tag: string) {
  const idx = form.value.pmh.indexOf(tag)
  if (idx >= 0) form.value.pmh.splice(idx, 1)
  else form.value.pmh.push(tag)
}

function addCustomPmh() {
  const v = customPmh.value.trim()
  if (!v) return
  if (!form.value.pmh.includes(v)) form.value.pmh.push(v)
  customPmh.value = ''
}

function addAllergy(substance = '') {
  form.value.allergy_status = 'PRESENT'
  form.value.allergies.push({ substance, reaction: '', severity: '中度' })
}

function addMedication() {
  form.value.medications.push({ name: '', dose_note: '' })
}

async function save() {
  saving.value = true
  try {
    const payload = {
      ...form.value,
      label: form.value.label.trim() || form.value.relation,
      pregnancy_status: showPregnancy.value ? form.value.pregnancy_status : '不适用',
    }
    let saved: PatientProfile
    if (activeId.value === 'new') {
      saved = await apiFetch<PatientProfile>('/api/profiles', {
        method: 'POST',
        body: JSON.stringify(payload),
      })
    } else {
      saved = await apiFetch<PatientProfile>(`/api/profiles/${activeId.value}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      })
    }
    store.showToast('健康档案已保存，下次预问诊将自动带入')
    activeId.value = saved.id
    await fetchProfiles()
  } catch (err: any) {
    store.showToast(err?.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function removeProfile() {
  if (activeId.value === 'new') return
  try {
    await apiFetch(`/api/profiles/${activeId.value}`, { method: 'DELETE' })
    store.showToast('已删除该档案')
    activeId.value = 'new'
    await fetchProfiles()
  } catch (err: any) {
    store.showToast(err?.message || '删除失败')
  }
}

onMounted(fetchProfiles)
</script>

<template>
  <div class="min-h-screen bg-[#fcfaf8]">
    <PatientTopbar />

    <main class="max-w-[920px] mx-auto px-4 sm:px-6 py-7 pb-16">
      <div class="flex flex-wrap items-center justify-between gap-3 mb-5">
        <div>
          <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm px-2 text-[#755760] mb-1.5" @click="router.push('/patient')">
            <ArrowLeft class="w-3.5 h-3.5" />
            <span>返回我的记录</span>
          </button>
          <h1 class="text-[26px] sm:text-[28px] font-normal tracking-[-0.03em] m-0">健康档案</h1>
          <p class="text-[13.5px] text-[#755760] m-0 mt-1">一次填写，每次预问诊自动脱敏带入医生端，不再重复口述或勾选。</p>
        </div>

        <button type="button" class="btn-mm btn-mm-sm" @click="loadIntoForm(null)">
          <Plus class="w-3.5 h-3.5" />
          <span>添加家庭成员</span>
        </button>
      </div>

      <!-- 成员切换 tabs -->
      <div v-if="profiles.length" class="flex flex-wrap gap-2 mb-4">
        <button
          v-for="p in profiles"
          :key="p.id"
          type="button"
          class="btn-mm btn-mm-sm"
          :class="activeId === p.id ? 'btn-mm-bark' : ''"
          @click="loadIntoForm(p)"
        >
          <span>{{ p.label }}</span>
          <span class="text-[12px] opacity-80">· {{ p.completion_pct }}%</span>
        </button>
      </div>

      <form class="card-mm p-5 sm:p-7 space-y-6" @submit.prevent="save">
        <!-- 1. 基础生理信息 -->
        <section>
          <div class="flex items-center justify-between mb-3">
            <h2 class="text-[16px] font-medium m-0">基础生理信息</h2>
            <span v-if="liveBmi" class="pill-mm pill-sand tabular">自动计算 BMI {{ liveBmi }}</span>
          </div>

          <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            <div>
              <label class="block text-[13px] text-[#755760] mb-1.5">关系</label>
              <div class="flex gap-1.5">
                <button
                  v-for="rel in (['本人', '儿童', '家属'] as const)"
                  :key="rel"
                  type="button"
                  class="flex-1 py-2 rounded-[10px] text-[13px] border cursor-pointer"
                  :class="form.relation === rel ? 'bg-[#28030f] text-[#f9f4f1] border-[#28030f]' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
                  @click="form.relation = rel; if (!form.label || ['本人', '儿童', '家属'].includes(form.label)) form.label = rel"
                >
                  {{ rel }}
                </button>
              </div>
            </div>

            <div>
              <label class="block text-[13px] text-[#755760] mb-1.5">档案标签（脱敏展示）</label>
              <input v-model="form.label" class="input-mm" placeholder="如：本人、宝宝（乐乐）" />
            </div>

            <div>
              <label class="block text-[13px] text-[#755760] mb-1.5">生理性别</label>
              <div class="flex gap-1.5">
                <button
                  v-for="sx in (['女', '男', '其他'] as const)"
                  :key="sx"
                  type="button"
                  class="flex-1 py-2 rounded-[10px] text-[13px] border cursor-pointer"
                  :class="form.sex === sx ? 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
                  @click="form.sex = sx"
                >
                  {{ sx }}
                </button>
              </div>
            </div>

            <div>
              <label class="block text-[13px] text-[#755760] mb-1.5">出生日期 / 年份</label>
              <input v-model="form.birth_date" class="input-mm" placeholder="YYYY-MM-DD 或 YYYY" />
            </div>

            <div>
              <label class="block text-[13px] text-[#755760] mb-1.5">身高（cm）</label>
              <input v-model="form.height_cm" type="number" step="0.1" class="input-mm" placeholder="例如：165" />
            </div>

            <div>
              <label class="block text-[13px] text-[#755760] mb-1.5">体重（kg）</label>
              <input v-model="form.weight_kg" type="number" step="0.1" class="input-mm" placeholder="例如：58" />
            </div>
          </div>

          <!-- 条件字段：育龄女性妊娠/哺乳状态（HL7 SDC enableWhen） -->
          <div v-if="showPregnancy" class="mt-4 pt-4 border-t border-[#f6ece4]">
            <label class="block text-[13px] text-[#755760] mb-1.5">妊娠或哺乳状态（影响医生安全用药评估）</label>
            <div class="flex flex-wrap gap-2">
              <button
                v-for="pg in (['无妊娠/哺乳', '妊娠期', '哺乳期', '不确定'] as const)"
                :key="pg"
                type="button"
                class="px-3.5 py-1.5 rounded-full text-[13px] border cursor-pointer"
                :class="form.pregnancy_status === pg ? (pg === '妊娠期' || pg === '哺乳期' ? 'bg-[#fceeed] text-[#b42318] border-[#f0c2be] font-medium' : 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium') : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
                @click="form.pregnancy_status = pg"
              >
                {{ pg }}
              </button>
            </div>
          </div>
        </section>

        <!-- 2. 过敏史（门诊病历封面必记项） -->
        <section class="pt-5 border-t border-[#f0dfd1]">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <h2 class="text-[16px] font-medium m-0">药物与食物过敏史</h2>
            <span class="text-[12px] text-[#755760]">临床安全红线，建议明确勾选</span>
          </div>

          <div class="flex flex-wrap gap-2 mb-3">
            <button
              v-for="opt in ([['DENIED', '否认已知过敏'], ['PRESENT', '有明确过敏史'], ['UNKNOWN', '暂不确定']] as const)"
              :key="opt[0]"
              type="button"
              class="px-3.5 py-2 rounded-[12px] text-[13px] border cursor-pointer"
              :class="form.allergy_status === opt[0] ? (opt[0] === 'PRESENT' ? 'bg-[#fceeed] text-[#b42318] border-[#f0c2be] font-medium' : opt[0] === 'DENIED' ? 'bg-[#eef5ef] text-[#2b6433] border-[#cce0cf] font-medium' : 'bg-[#fcf3e1] text-[#8c5209] border-[#ebd4a4] font-medium') : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
              @click="form.allergy_status = opt[0]"
            >
              {{ opt[1] }}
            </button>
          </div>

          <div v-if="form.allergy_status === 'PRESENT'" class="space-y-2.5 bg-[#f9f4f1] rounded-[16px] p-4">
            <div class="flex flex-wrap gap-1.5 mb-1">
              <button
                v-for="s in allergySuggestions"
                :key="s"
                type="button"
                class="px-2.5 py-1 rounded-full text-[12px] bg-white border border-[#f0dfd1] text-[#755760] hover:text-[#28030f] cursor-pointer"
                @click="addAllergy(s)"
              >
                + {{ s }}
              </button>
            </div>

            <div v-for="(al, idx) in form.allergies" :key="idx" class="grid grid-cols-1 sm:grid-cols-[1.1fr_1.3fr_auto_auto] gap-2 items-center">
              <input v-model="al.substance" class="input-mm" placeholder="过敏原（如：青霉素）" />
              <input v-model="al.reaction" class="input-mm" placeholder="反应（如：皮疹、喘憋）" />
              <div class="flex gap-1">
                <button
                  v-for="sv in (['轻度', '中度', '重度'] as const)"
                  :key="sv"
                  type="button"
                  class="px-2 py-1.5 rounded-[8px] text-[12px] border cursor-pointer"
                  :class="al.severity === sv ? 'bg-[#28030f] text-[#f9f4f1] border-[#28030f]' : 'bg-white text-[#755760] border-[#f0dfd1]'"
                  @click="al.severity = sv"
                >
                  {{ sv }}
                </button>
              </div>
              <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm px-2 text-[#755760] hover:text-[#b42318]" @click="form.allergies.splice(idx, 1)">
                <Trash2 class="w-3.5 h-3.5" />
              </button>
            </div>

            <button type="button" class="btn-mm btn-mm-sm" @click="addAllergy('')">
              <Plus class="w-3.5 h-3.5" />新增过敏项
            </button>
          </div>
        </section>

        <!-- 3. 既往慢病 / 手术外伤史 -->
        <section class="pt-5 border-t border-[#f0dfd1]">
          <h2 class="text-[16px] font-medium m-0 mb-2.5">既往慢病与手术外伤史（选填）</h2>
          <div class="flex flex-wrap gap-1.5 mb-2.5">
            <button
              v-for="tag in pmhOptions"
              :key="tag"
              type="button"
              class="px-3 py-1.5 rounded-full text-[13px] border cursor-pointer"
              :class="form.pmh.includes(tag) ? 'bg-[#fbf582] text-[#28030f] border-[#e6dc55] font-medium' : 'bg-[#fcfaf8] text-[#28030f] border-[#f0dfd1]'"
              @click="togglePmh(tag)"
            >
              {{ tag }}
            </button>
          </div>
          <div class="flex gap-2">
            <input v-model="customPmh" class="input-mm" placeholder="补充其他疾病或手术史，例如：2021 年阑尾切除术" @keydown.enter.prevent="addCustomPmh" />
            <button type="button" class="btn-mm btn-mm-sm" @click="addCustomPmh">添加</button>
          </div>
          <div v-if="form.pmh.filter(x => !pmhOptions.includes(x)).length" class="flex flex-wrap gap-1.5 mt-2">
            <span
              v-for="x in form.pmh.filter(t => !pmhOptions.includes(t))"
              :key="x"
              class="pill-mm pill-sun cursor-pointer"
              @click="togglePmh(x)"
            >
              {{ x }} ×
            </span>
          </div>
        </section>

        <!-- 4. 当前长期用药 -->
        <section class="pt-5 border-t border-[#f0dfd1]">
          <div class="flex items-center justify-between mb-2.5">
            <h2 class="text-[16px] font-medium m-0">当前长期用药（选填）</h2>
            <button type="button" class="btn-mm btn-mm-sm" @click="addMedication">
              <Plus class="w-3.5 h-3.5" />添加药物
            </button>
          </div>
          <div v-if="form.medications.length === 0" class="text-[13px] text-[#755760]">无长期用药可不填；包含常见慢病药、处方药或近期常服保健品。</div>
          <div v-else class="space-y-2">
            <div v-for="(m, idx) in form.medications" :key="idx" class="grid grid-cols-1 sm:grid-cols-[1.2fr_1.4fr_auto] gap-2 items-center">
              <input v-model="m.name" class="input-mm" placeholder="药名（如：氨氯地平片）" />
              <input v-model="m.dose_note" class="input-mm" placeholder="备注（如：每日 1 次 / 按需）" />
              <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm px-2 text-[#755760] hover:text-[#b42318]" @click="form.medications.splice(idx, 1)">
                <Trash2 class="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        </section>

        <!-- 5. 家族与生活史 -->
        <section class="pt-5 border-t border-[#f0dfd1] grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label class="block text-[13px] text-[#755760] mb-1.5">家族史（选填）</label>
            <input v-model="form.family_history" class="input-mm" placeholder="如：父亲有高血压、否认家族肿瘤史" />
          </div>
          <div>
            <label class="block text-[13px] text-[#755760] mb-1.5">吸烟饮酒习惯（选填）</label>
            <input v-model="form.smoking_alcohol" class="input-mm" placeholder="如：不吸烟，偶饮酒" />
          </div>
        </section>

        <div class="pt-5 border-t border-[#f0dfd1] flex flex-wrap items-center justify-between gap-3">
          <div class="inline-flex items-center gap-1.5 text-[12.5px] text-[#755760]">
            <ShieldCheck class="w-4 h-4" />
            <span>医生端仅展示脱敏临床字段，不包含账号或真实姓名</span>
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <template v-if="activeId !== 'new' && confirmDelete">
              <button type="button" class="btn-mm btn-mm-sm text-[#b42318] border-[#f0c2be] bg-[#fceeed]" @click="removeProfile">确认删除</button>
              <button type="button" class="btn-mm btn-mm-ghost btn-mm-sm" @click="confirmDelete = false">取消</button>
            </template>
            <button v-else-if="activeId !== 'new'" type="button" class="btn-mm btn-mm-ghost btn-mm-sm text-[#755760]" @click="confirmDelete = true">删除此档案</button>
            <button type="submit" class="btn-mm btn-mm-sun" :disabled="saving">{{ saving ? '保存中…' : '保存健康档案' }}</button>
          </div>
        </div>
      </form>
    </main>
  </div>
</template>
