<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { apiFetch, type GuardConfig, type GuardMode, type ProviderItem } from '../api'
import { useAppStore } from '../stores/app'
import DoctorShell from '../components/DoctorShell.vue'

const store = useAppStore()
const providers = ref<ProviderItem[]>([])
const activeId = ref('glm')
const draftKey = ref('')
const showKey = ref(false)
const testResult = ref<{ ok: boolean; latency_ms: number; message: string } | null>(null)
const testing = ref(false)

const guard = ref<GuardConfig>({
  mode: 'off',
  base_url: 'http://localhost:8001/v1',
  api_key_masked: '',
  has_key: false,
  model: 'ShaddockNH3/mediguard-mini-4b-grpo',
  timeout_s: 5,
  max_tokens: 256,
  disable_thinking: true,
  redact_pii: false,
})
const guardDraftKey = ref('')
const guardShowKey = ref(false)
const guardTesting = ref(false)
const guardTestResult = ref<{ ok: boolean; latency_ms: number; message: string } | null>(null)

const GUARD_MODES: { value: GuardMode; label: string }[] = [
  { value: 'off', label: '关闭' },
  { value: 'shadow', label: '影子观测' },
  { value: 'dept_only', label: '仅错科提示' },
  { value: 'assist', label: '协同防御' },
]

const current = computed(() => providers.value.find(p => p.provider_id === activeId.value) || providers.value[0])

async function load() {
  const [data, guardData] = await Promise.all([
    apiFetch<{ items: ProviderItem[] }>('/api/providers'),
    apiFetch<GuardConfig>('/api/guard/config'),
  ])
  providers.value = data.items
  if (current.value) draftKey.value = current.value.api_key_masked
  guard.value = guardData
  guardDraftKey.value = guardData.api_key_masked
}

async function testGuard() {
  guardTesting.value = true
  guardTestResult.value = null
  try {
    guardTestResult.value = await apiFetch('/api/guard/test', {
      method: 'POST',
      body: JSON.stringify({
        base_url: guard.value.base_url,
        api_key: guardDraftKey.value,
        model: guard.value.model,
        redact_pii: guard.value.redact_pii,
      }),
    })
  } finally {
    guardTesting.value = false
  }
}

async function saveGuard() {
  await apiFetch('/api/guard/config', {
    method: 'PUT',
    body: JSON.stringify({
      mode: guard.value.mode,
      base_url: guard.value.base_url,
      api_key: guardDraftKey.value.startsWith('•') ? null : guardDraftKey.value,
      model: guard.value.model,
      timeout_s: guard.value.timeout_s,
      max_tokens: guard.value.max_tokens,
      disable_thinking: guard.value.disable_thinking,
      redact_pii: guard.value.redact_pii,
    }),
  })
  store.showToast('已保存前置安全守卫热配置')
  await load()
}

function selectProvider(id: string) {
  activeId.value = id
  testResult.value = null
  showKey.value = false
  const found = providers.value.find(p => p.provider_id === id)
  draftKey.value = found?.api_key_masked || ''
}

async function testConn() {
  if (!current.value) return
  testing.value = true
  testResult.value = null
  try {
    testResult.value = await apiFetch('/api/providers/test', {
      method: 'POST',
      body: JSON.stringify({
        provider_id: current.value.provider_id,
        base_url: current.value.base_url,
        api_key: draftKey.value,
        model: current.value.model,
        redact_pii: current.value.redact_pii,
      }),
    })
  } finally {
    testing.value = false
  }
}

async function save() {
  if (!current.value) return
  await apiFetch(`/api/providers/${current.value.provider_id}`, {
    method: 'PUT',
    body: JSON.stringify({
      base_url: current.value.base_url,
      api_key: draftKey.value.startsWith('•') ? null : draftKey.value,
      model: current.value.model,
      enabled: current.value.enabled,
      redact_pii: current.value.redact_pii,
    }),
  })
  store.showToast(`已保存 ${current.value.name} 配置`)
  await load()
}

onMounted(load)
</script>

<template>
  <DoctorShell>
    <h1 class="text-[26px] sm:text-[28px] font-normal tracking-[-0.03em] m-0 mb-5">模型服务商配置</h1>

    <div class="card-mm overflow-hidden grid grid-cols-1 md:grid-cols-[204px_minmax(0,1fr)]">
      <div class="bg-[#f9f4f1] border-b md:border-b-0 md:border-r border-[#f0dfd1] p-3 flex md:flex-col gap-1 overflow-x-auto">
        <button
          v-for="p in providers"
          :key="p.provider_id"
          class="inline-flex items-center gap-2 px-3 py-2 rounded-[12px] text-[13.5px] border-none cursor-pointer text-left whitespace-nowrap shrink-0"
          :class="current?.provider_id === p.provider_id ? 'bg-[#28030f] text-[#f9f4f1] font-medium' : 'bg-transparent text-[#755760] hover:bg-[#f6ece4]'"
          @click="selectProvider(p.provider_id)"
        >
          <span class="w-1.5 h-1.5 rounded-full shrink-0" :class="p.enabled ? 'bg-[#407648]' : 'bg-[#b5a3a8]'" />
          <span>{{ p.name }}</span>
        </button>
      </div>

      <div v-if="current" class="p-5 sm:p-7 flex flex-col gap-4">
        <div>
          <strong class="text-[18px]">{{ current.name }}</strong>
          <div class="text-[12.5px] text-[#755760] mt-0.5">{{ current.note }}</div>
        </div>

        <div class="flex flex-col gap-1.5">
          <label class="text-[13px] font-medium text-[#755760]">API Key</label>
          <div class="flex flex-wrap sm:flex-nowrap gap-2">
            <input v-model="draftKey" :type="showKey ? 'text' : 'password'" class="input-mm" placeholder="留空回落服务端环境变量" />
            <button class="btn-mm btn-mm-sm" @click="showKey = !showKey">{{ showKey ? '隐藏' : '显示' }}</button>
            <button class="btn-mm btn-mm-sun btn-mm-sm" :disabled="testing" @click="testConn">{{ testing ? '测试中…' : '测试' }}</button>
          </div>
          <div v-if="testResult" class="text-[12.5px] px-3 py-2 rounded-[10px]" :class="testResult.ok ? 'bg-[#eef5ef] text-[#2b6433]' : 'bg-[#fceeed] text-[#b42318]'">
            {{ testResult.ok ? '连通正常' : '连接失败' }} · {{ testResult.latency_ms }} ms · {{ testResult.message }}
          </div>
        </div>

        <div class="flex flex-col gap-1.5">
          <label class="text-[13px] font-medium text-[#755760]">接口地址（OpenAI 兼容）</label>
          <input v-model="current.base_url" class="input-mm" />
        </div>

        <div class="flex flex-col gap-1.5">
          <label class="text-[13px] font-medium text-[#755760]">模型名称</label>
          <input v-model="current.model" class="input-mm" />
        </div>

        <div class="flex flex-col">
          <div class="flex items-center justify-between py-2.5 border-b border-[#f6ece4] text-[13.5px]">
            <span>启用该服务商</span>
            <button class="w-9 h-[22px] rounded-full border-none cursor-pointer relative transition" :class="current.enabled ? 'bg-[#28030f]' : 'bg-[#f0dfd1]'" @click="current.enabled = !current.enabled">
              <span class="absolute top-[3px] w-4 h-4 rounded-full bg-white transition-all" :style="{ left: current.enabled ? '17px' : '3px' }" />
            </button>
          </div>
          <div class="flex items-center justify-between py-2.5 text-[13.5px]">
            <span>外发前自动脱敏姓名 / 手机 / 证件号</span>
            <button class="w-9 h-[22px] rounded-full border-none cursor-pointer relative transition" :class="current.redact_pii ? 'bg-[#28030f]' : 'bg-[#f0dfd1]'" @click="current.redact_pii = !current.redact_pii">
              <span class="absolute top-[3px] w-4 h-4 rounded-full bg-white transition-all" :style="{ left: current.redact_pii ? '17px' : '3px' }" />
            </button>
          </div>
        </div>

        <div class="flex justify-end">
          <button class="btn-mm btn-mm-bark" @click="save">保存配置</button>
        </div>
      </div>
    </div>

    <div class="card-mm p-5 sm:p-7 mt-5 flex flex-col gap-4">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <strong class="text-[18px]">前置安全守卫（MediGuard-Mini · L2）</strong>
          <div class="text-[12.5px] text-[#755760] mt-0.5">独立仓库可选接入；保存后立即热生效，无需重启 AI 服务。</div>
        </div>
        <div class="inline-flex flex-wrap gap-1 p-1 rounded-[12px] bg-[#f9f4f1] border border-[#f0dfd1]">
          <button
            v-for="m in GUARD_MODES"
            :key="m.value"
            class="px-3 py-1.5 rounded-[9px] text-[12.5px] border-none cursor-pointer transition"
            :class="guard.mode === m.value ? 'bg-[#28030f] text-[#f9f4f1] font-medium' : 'bg-transparent text-[#755760] hover:bg-[#f6ece4]'"
            @click="guard.mode = m.value"
          >
            {{ m.label }}
          </button>
        </div>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div class="flex flex-col gap-1.5">
          <label class="text-[13px] font-medium text-[#755760]">守卫接口地址（OpenAI 兼容）</label>
          <input v-model="guard.base_url" class="input-mm" placeholder="http://localhost:8001/v1" />
        </div>
        <div class="flex flex-col gap-1.5">
          <label class="text-[13px] font-medium text-[#755760]">模型名称</label>
          <input v-model="guard.model" class="input-mm" placeholder="ShaddockNH3/mediguard-mini-4b-grpo" />
        </div>
      </div>

      <div class="flex flex-col gap-1.5">
        <label class="text-[13px] font-medium text-[#755760]">API Key（可选）</label>
        <div class="flex flex-wrap sm:flex-nowrap gap-2">
          <input v-model="guardDraftKey" :type="guardShowKey ? 'text' : 'password'" class="input-mm" placeholder="本地服务可留空" />
          <button class="btn-mm btn-mm-sm" @click="guardShowKey = !guardShowKey">{{ guardShowKey ? '隐藏' : '显示' }}</button>
          <button class="btn-mm btn-mm-sun btn-mm-sm" :disabled="guardTesting" @click="testGuard">{{ guardTesting ? '探测中…' : '测试契约' }}</button>
        </div>
        <div v-if="guardTestResult" class="text-[12.5px] px-3 py-2 rounded-[10px]" :class="guardTestResult.ok ? 'bg-[#eef5ef] text-[#2b6433]' : 'bg-[#fceeed] text-[#b42318]'">
          {{ guardTestResult.ok ? '契约通过' : '探针失败' }} · {{ guardTestResult.latency_ms }} ms · {{ guardTestResult.message }}
        </div>
      </div>

      <div class="flex flex-col">
        <div class="flex items-center justify-between py-2.5 border-b border-[#f6ece4] text-[13.5px]">
          <span>关闭思考模式（Qwen3.5 直出 JSON）</span>
          <button class="w-9 h-[22px] rounded-full border-none cursor-pointer relative transition" :class="guard.disable_thinking ? 'bg-[#28030f]' : 'bg-[#f0dfd1]'" @click="guard.disable_thinking = !guard.disable_thinking">
            <span class="absolute top-[3px] w-4 h-4 rounded-full bg-white transition-all" :style="{ left: guard.disable_thinking ? '17px' : '3px' }" />
          </button>
        </div>
        <div class="flex items-center justify-between py-2.5 text-[13.5px]">
          <span>调用守卫前自动脱敏姓名 / 手机 / 证件号</span>
          <button class="w-9 h-[22px] rounded-full border-none cursor-pointer relative transition" :class="guard.redact_pii ? 'bg-[#28030f]' : 'bg-[#f0dfd1]'" @click="guard.redact_pii = !guard.redact_pii">
            <span class="absolute top-[3px] w-4 h-4 rounded-full bg-white transition-all" :style="{ left: guard.redact_pii ? '17px' : '3px' }" />
          </button>
        </div>
      </div>

      <div class="flex justify-end">
        <button class="btn-mm btn-mm-bark" @click="saveGuard">保存守卫配置</button>
      </div>
    </div>
  </DoctorShell>
</template>
