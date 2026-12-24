<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ChevronDown, ClipboardCheck, FileText, HeartPulse, ListPlus, MessageSquare, ShieldCheck, Stethoscope, UserCheck } from 'lucide-vue-next'
import { useAppStore } from '../stores/app'

const router = useRouter()
const store = useAppStore()

const perspective = ref<'patient' | 'doctor'>('patient')
const activeTab = ref<'info' | 'chat' | 'soap' | 'prep'>('chat')
const openFaq = ref<number>(0)

const faqs = [
  {
    q: '为什么必须登录后才能使用？',
    a: '预问诊包含个人症状描述、图片和检验报告，登录后才能保证会话归属清晰、支持断点续聊，并严格隔离患者与医生权限。',
  },
  {
    q: '突发胸痛、呼吸困难等急症适合用吗？',
    a: '不适合。本系统面向常规非急诊门诊预约与候诊准备。如误挂普通门诊且输入高危信号，系统会立即提示前往急诊分诊或拨打 120。',
  },
  {
    q: '系统会自动下诊断或推荐药物吗？',
    a: '不会。所有模型输出均经过合规核查，禁止输出确诊结论、处方或用药剂量；SOAP 草稿中的医疗建议（Plan）栏始终留白，仅由接诊医生填写。',
  },
  {
    q: '个人隐私信息如何处理？',
    a: '外发至外部大模型前，网关层会自动遮蔽姓名、手机号、身份证号、邮箱与常见门牌住址；医生端可追溯原文，但无需暴露无关敏感字段。',
  },
  {
    q: '支持切换或接入本地模型吗？',
    a: '支持。医生或管理员登录后可在「模型网关」中自选智谱 GLM、DeepSeek、本地 Ollama、vLLM 或任意 OpenAI 兼容接口，并支持实时连通测试。',
  },
]

const isDoctor = computed(() => store.user?.role === 'doctor')
const isLoggedIn = computed(() => Boolean(store.user))

const primaryCtaLabel = computed(() => {
  if (!isLoggedIn.value) return '开始预问诊'
  return isDoctor.value ? '进入接诊队列' : '进入我的记录'
})

function goPrimary() {
  if (!isLoggedIn.value) router.push('/auth')
  else router.push(isDoctor.value ? '/doctor/queue' : '/patient')
}

function goDoctor() {
  if (isDoctor.value) router.push('/doctor/queue')
  else router.push('/auth?role=doctor')
}

function scrollTo(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' })
}
</script>

<template>
  <div class="min-h-screen bg-[#fcfaf8]">
    <!-- 公共顶栏：max-w 居中平衡留白，4 个互不重复的页内锚点 + 右侧认证按钮 -->
    <header
      class="sticky top-0 z-40 h-[72px]"
      style="background: rgb(255 255 255 / 0.84); backdrop-filter: blur(8px);"
    >
      <div class="max-w-[1280px] h-full mx-auto px-4 sm:px-7 flex items-center justify-between gap-4">
        <button class="inline-flex items-center gap-2 border-none bg-transparent text-[#28030f] font-semibold text-[17px] cursor-pointer whitespace-nowrap" @click="router.push('/')">
          <HeartPulse class="w-5 h-5" />
          <span>MedMind</span>
        </button>

        <nav class="hidden md:flex items-center gap-9 text-[14px] text-[#28030f]">
          <button class="border-none bg-transparent cursor-pointer hover:text-[#588f60] whitespace-nowrap" @click="scrollTo('features')">主要功能</button>
          <button class="border-none bg-transparent cursor-pointer hover:text-[#588f60] whitespace-nowrap" @click="scrollTo('flow')">使用流程</button>
          <button class="border-none bg-transparent cursor-pointer hover:text-[#588f60] whitespace-nowrap" @click="scrollTo('scope')">适用范围</button>
          <button class="border-none bg-transparent cursor-pointer hover:text-[#588f60] whitespace-nowrap" @click="scrollTo('faq')">常见问题</button>
        </nav>

        <div class="flex items-center gap-2">
          <button v-if="isLoggedIn" class="btn-mm btn-mm-sun btn-mm-sm" @click="goPrimary">{{ primaryCtaLabel }}</button>
          <button v-else class="btn-mm btn-mm-ghost btn-mm-sm" @click="router.push('/auth')">登录</button>
        </div>
      </div>
    </header>

    <section class="max-w-[1180px] mx-auto px-4 sm:px-6 pt-8 sm:pt-12 pb-9 text-center">
      <h1 class="text-[34px] sm:text-[50px] lg:text-[56px] leading-[1.12] tracking-[-0.04em] font-normal text-[#28030f] m-0 mb-4">
        门诊预问诊与<br />结构化记录辅助
      </h1>
      <p class="max-w-[520px] mx-auto mb-6 text-[15px] sm:text-[16px] leading-[1.6] text-[#755760]">
        面向常规非急诊门诊候诊前：选填轻问卷、口述与上传化验单，生成可核对原文的 SOAP 草稿，由接诊医生审核填写。
      </p>
      <div class="inline-flex flex-wrap justify-center gap-2.5 mb-8">
        <button v-if="!isLoggedIn" class="btn-mm btn-mm-sun" @click="router.push('/auth?mode=register')">开始预问诊</button>
        <button v-else class="btn-mm btn-mm-sun" @click="goPrimary">{{ primaryCtaLabel }}</button>
        <button class="btn-mm btn-mm-ghost" @click="scrollTo('flow')">查看流程</button>
      </div>

      <!-- 交互式示例预览区：底部切换真正切换「患者视角 / 医生视角」 -->
      <div class="heidi-stage max-w-[1040px] mx-auto px-4 sm:px-7 pt-9 sm:pt-11 pb-7 rounded-[24px] sm:rounded-[36px] flex flex-col items-center gap-6">
        <div v-if="perspective === 'patient'" class="inline-flex flex-wrap justify-center gap-1 bg-white p-1.5 rounded-[12px]" style="box-shadow: var(--shadow-xs)">
          <button class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[8px] text-[13px] border-none cursor-pointer" :class="activeTab === 'chat' ? 'bg-[#f9f4f1] font-semibold text-[#28030f]' : 'bg-transparent text-[#755760]'" @click="activeTab = 'chat'">
            <MessageSquare class="w-3.5 h-3.5" />主诉与追问
          </button>
          <button class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[8px] text-[13px] border-none cursor-pointer" :class="activeTab === 'info' ? 'bg-[#f9f4f1] font-semibold text-[#28030f]' : 'bg-transparent text-[#755760]'" @click="activeTab = 'info'">
            <ListPlus class="w-3.5 h-3.5" />已提取信息
          </button>
          <button class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[8px] text-[13px] border-none cursor-pointer" :class="activeTab === 'prep' ? 'bg-[#f9f4f1] font-semibold text-[#28030f]' : 'bg-transparent text-[#755760]'" @click="activeTab = 'prep'">
            <ClipboardCheck class="w-3.5 h-3.5" />准备清单
          </button>
        </div>

        <div v-if="perspective === 'patient'" class="w-full max-w-[680px] min-h-[168px] bg-white rounded-[24px] px-6 sm:px-8 py-6 text-left flex flex-col justify-center gap-2.5" style="box-shadow: var(--shadow-float)">
          <template v-if="activeTab === 'chat'">
            <div class="text-[12px] text-[#755760]">皮肤科示例 · 第 1 / 3 轮</div>
            <div class="text-[16px] text-[#28030f]">「前臂外侧起了一片小红疹，有点痒，昨天下午开始的。」</div>
            <div class="flex flex-wrap gap-2 pt-1">
              <span class="pill-mm pill-sun">更换了洗衣液</span>
              <span class="pill-mm pill-sand">海鲜或新食物</span>
              <span class="pill-mm pill-sand">无明显新接触</span>
            </div>
          </template>
          <template v-else-if="activeTab === 'info'">
            <div class="grid grid-cols-2 gap-3 text-[14px]">
              <div><span class="text-[#755760] text-[12px] block">部位与症状</span>前臂外侧红疹伴瘙痒</div>
              <div><span class="text-[#755760] text-[12px] block">持续时间</span>约 1 天</div>
              <div><span class="text-[#755760] text-[12px] block">可疑诱因</span>更换洗衣液</div>
              <div><span class="text-[#755760] text-[12px] block">药物过敏史</span><span class="text-[#8c5209]">待补充</span></div>
            </div>
          </template>
          <template v-else>
            <div class="text-[12px] text-[#755760]">候诊前准备</div>
            <ul class="m-0 pl-5 text-[14.5px] leading-[1.75] text-[#28030f]">
              <li>携带近期血常规原件或电子报告</li>
              <li>进诊室可询问医生：是否需要接触性过敏原筛查？</li>
            </ul>
          </template>
        </div>

        <div v-else class="w-full max-w-[760px] min-h-[168px] bg-white rounded-[24px] p-5 sm:p-6 grid grid-cols-1 sm:grid-cols-2 gap-4 text-left" style="box-shadow: var(--shadow-float)">
          <div class="bg-[#f9f4f1] rounded-[16px] p-4 text-[13px] leading-[1.6]">
            <div class="mono text-[12px] text-[#755760] mb-1.5">原始证据 [单1] · 血常规</div>
            <div class="flex justify-between gap-2">
              <span>嗜酸性粒细胞%</span>
              <span class="tabular font-semibold">7.8%</span>
            </div>
            <div class="text-[12px] text-[#8c5209] mt-1">参考区间 0.4–8.0%（偏高临界）</div>
          </div>
          <div class="p-1 flex flex-col justify-center gap-2 text-[13.5px]">
            <div class="inline-flex items-center gap-1.5 text-[12px] text-[#755760]"><FileText class="w-3.5 h-3.5" />SOAP 草稿（医生端点击可溯源）</div>
            <div>O：嗜酸性粒细胞% 7.8%（接近上限）<span class="mono text-[12px] px-1.5 py-0.5 rounded bg-[#f6ece4] ml-1">单1</span></div>
            <div class="text-[12.5px] text-[#755760] pt-1 border-t border-[#f6ece4]">P · 医疗建议：<span class="pill-mm pill-sun">留白 · 仅医生填写</span></div>
          </div>
        </div>

        <div class="inline-flex bg-[#f9f4f1] p-1.5 rounded-[16px] gap-1" style="box-shadow: var(--shadow-xs)">
          <button class="px-4 py-2 rounded-[12px] text-[13.5px] font-medium border-none cursor-pointer" :class="perspective === 'patient' ? 'bg-[#28030f] text-[#f9f4f1]' : 'bg-transparent text-[#755760]'" @click="perspective = 'patient'">
            患者视角
          </button>
          <button class="px-4 py-2 rounded-[12px] text-[13.5px] font-medium border-none cursor-pointer" :class="perspective === 'doctor' ? 'bg-[#28030f] text-[#f9f4f1]' : 'bg-transparent text-[#755760]'" @click="perspective = 'doctor'">
            医生视角
          </button>
        </div>
      </div>
    </section>

    <section id="features" class="max-w-[1180px] mx-auto px-4 sm:px-6 py-12">
      <h2 class="text-[28px] sm:text-[42px] leading-[1.15] tracking-[-0.04em] font-normal mb-7">主要功能</h2>

      <div class="bg-[#f9f4f1] rounded-[24px] sm:rounded-[36px] p-6 sm:p-10 grid grid-cols-1 md:grid-cols-2 gap-8 items-center mb-5">
        <div>
          <h3 class="text-[22px] sm:text-[24px] font-medium tracking-[-0.02em] m-0 mb-2.5">简洁追问与应急提示</h3>
          <p class="text-[15px] text-[#755760] leading-[1.65] m-0">信息不足时每次仅追问 1–2 个问题；若患者误挂普通门诊且描述高危急症信号，立即提示前往急诊分诊或拨打 120。</p>
        </div>
        <div class="bg-white border border-[#f0dfd1] rounded-[24px] p-5" style="box-shadow: var(--shadow-xs)">
          <div class="text-[12px] text-[#755760] mb-2">追问示例 · 皮肤科</div>
          <div class="text-[15px] mb-3">发病前是否接触过新的洗衣液、食物或药物？</div>
          <div class="flex flex-wrap gap-2">
            <span class="pill-mm pill-sun">更换了洗衣液</span>
            <span class="pill-mm pill-sand">海鲜过敏史</span>
            <span class="pill-mm pill-sand">无明显变化</span>
          </div>
        </div>
      </div>

      <div class="bg-[#f9f4f1] rounded-[24px] sm:rounded-[36px] p-6 sm:p-10 grid grid-cols-1 md:grid-cols-2 gap-8 items-center">
        <div>
          <h3 class="text-[22px] sm:text-[24px] font-medium tracking-[-0.02em] m-0 mb-2.5">双栏溯源 SOAP 草稿</h3>
          <p class="text-[15px] text-[#755760] leading-[1.65] m-0">左侧保留原始对话、患处照片与化验单提取明细，右侧生成结构化 SOAP 草稿；点击引用编号即可定位原文，医疗建议栏强制留白。</p>
        </div>
        <div class="bg-white border border-[#f0dfd1] rounded-[24px] p-5" style="box-shadow: var(--shadow-xs)">
          <div class="flex items-center justify-between mb-2">
            <span class="text-[12px] text-[#755760]">YM-1012 · 血常规摘录</span>
            <span class="pill-mm pill-warn">偏高临界</span>
          </div>
          <div class="flex items-center justify-between pt-2.5 border-t border-[#f6ece4] text-[14px]">
            <span>嗜酸性粒细胞%</span>
            <span class="tabular font-semibold">7.8%（参考 0.4–8.0%）</span>
          </div>
        </div>
      </div>
    </section>

    <!-- 使用流程（对齐 Heidi 3 步横向引导） -->
    <section id="flow" class="max-w-[1180px] mx-auto px-4 sm:px-6 py-10 text-center">
      <h2 class="text-[28px] sm:text-[42px] leading-[1.15] tracking-[-0.04em] font-normal mb-8">三步完成预问诊</h2>
      <div class="grid grid-cols-1 md:grid-cols-3 gap-6 text-left">
        <div class="bg-white border border-[#f0dfd1] rounded-[24px] p-6" style="box-shadow: var(--shadow-xs)">
          <div class="w-10 h-10 rounded-full bg-[#fbf582] flex items-center justify-center mb-4">
            <UserCheck class="w-5 h-5 text-[#28030f]" />
          </div>
          <div class="text-[16px] font-medium mb-1.5">1. 登录并选择科室</div>
          <div class="text-[14px] text-[#755760] leading-[1.6]">使用患者账号登录，选择拟就诊科室并按需加载对应问诊要点。</div>
        </div>
        <div class="bg-white border border-[#f0dfd1] rounded-[24px] p-6" style="box-shadow: var(--shadow-xs)">
          <div class="w-10 h-10 rounded-full bg-[#fbf582] flex items-center justify-center mb-4">
            <ShieldCheck class="w-5 h-5 text-[#28030f]" />
          </div>
          <div class="text-[16px] font-medium mb-1.5">2. 口述与上传资料</div>
          <div class="text-[14px] text-[#755760] leading-[1.6]">描述症状并上传患处照或化验单；外发前自动脱敏并完成急危筛查。</div>
        </div>
        <div class="bg-white border border-[#f0dfd1] rounded-[24px] p-6" style="box-shadow: var(--shadow-xs)">
          <div class="w-10 h-10 rounded-full bg-[#fbf582] flex items-center justify-center mb-4">
            <Stethoscope class="w-5 h-5 text-[#28030f]" />
          </div>
          <div class="text-[16px] font-medium mb-1.5">3. 医生审核与签署</div>
          <div class="text-[14px] text-[#755760] leading-[1.6]">接诊医生对照原始证据审核 SOAP 草稿，在留白的 Plan 区填写建议。</div>
        </div>
      </div>
    </section>

    <section id="scope" class="max-w-[1180px] mx-auto px-4 sm:px-6 py-10">
      <div class="grid grid-cols-1 md:grid-cols-3 gap-5">
        <div class="card-mm p-7">
          <div class="text-[20px] font-medium mb-2">覆盖 6 个常见科室</div>
          <div class="text-[14px] text-[#755760] leading-[1.6]">皮肤科、呼吸内科、消化内科、儿科、耳鼻喉科与心内科，均按需加载独立问诊规范。</div>
        </div>
        <div class="bg-[#fbf582] rounded-[24px] p-7">
          <div class="text-[20px] font-medium mb-2">医疗建议强制留白</div>
          <div class="text-[14px] text-[#28030f] leading-[1.6]">系统严禁输出疾病确诊、处方或用药剂量，Plan 区域仅由接诊医生审核签写。</div>
        </div>
        <div class="card-mm p-7">
          <div class="text-[20px] font-medium mb-2">外发前自动脱敏</div>
          <div class="text-[14px] text-[#755760] leading-[1.6]">调用外部模型前自动遮蔽姓名、手机号、身份证号、邮箱与常见门牌住址。</div>
        </div>
      </div>
    </section>

    <!-- 常见问题（对齐 Heidi 手风琴 FAQ） -->
    <section id="faq" class="max-w-[820px] mx-auto px-4 sm:px-6 pt-8 pb-16">
      <h2 class="text-[28px] sm:text-[40px] leading-[1.15] tracking-[-0.04em] font-normal text-center mb-7">常见问题</h2>
      <div class="flex flex-col gap-2.5">
        <div
          v-for="(item, idx) in faqs"
          :key="idx"
          class="rounded-[20px] transition"
          :class="openFaq === idx ? 'bg-white border border-[#f0dfd1]' : 'bg-transparent hover:bg-[#f9f4f1]'"
        >
          <button
            type="button"
            class="w-full px-5 py-4 flex items-center justify-between gap-4 border-none bg-transparent text-left text-[15px] font-medium text-[#28030f] cursor-pointer"
            @click="openFaq = openFaq === idx ? -1 : idx"
          >
            <span>{{ item.q }}</span>
            <ChevronDown class="w-4 h-4 shrink-0 text-[#755760] transition-transform" :class="openFaq === idx ? 'rotate-180' : ''" />
          </button>
          <div v-if="openFaq === idx" class="px-5 pb-4 text-[14px] leading-[1.7] text-[#755760]">
            {{ item.a }}
          </div>
        </div>
      </div>
    </section>

    <footer class="bg-[#f9f4f1] rounded-t-[36px] px-6 py-10 text-[13px] text-[#755760]">
      <div class="max-w-[1132px] mx-auto flex flex-wrap items-center justify-between gap-4">
        <span class="inline-flex items-center gap-2 font-semibold text-[#28030f] text-[15px]"><HeartPulse class="w-4 h-4" />MedMind</span>
        <span>仅作常规门诊预问诊辅助与信息整理，不构成医疗诊断或处方建议；急危症状请直接就医或拨打 120。</span>
        <button type="button" class="border-none bg-transparent text-[#755760] hover:text-[#28030f] underline cursor-pointer p-0 text-[13px]" @click="goDoctor">医生端入口</button>
      </div>
    </footer>
  </div>
</template>
