<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { apiFetch, type ProviderItem } from '../api'
import { useAppStore } from '../stores/app'
import DoctorShell from '../components/DoctorShell.vue'

const store = useAppStore()
const providers = ref<ProviderItem[]>([])
const activeId = ref('glm')
const draftKey = ref('')
const showKey = ref(false)
const testResult = ref<{ ok: boolean; latency_ms: number; message: string } | null>(null)
const testing = ref(false)

const current = computed(() => providers.value.find(p => p.provider_id === activeId.value) || providers.value[0])

async function load() {
  const data = await apiFetch<{ items: ProviderItem[] }>('/api/providers')
  providers.value = data.items
  if (current.value) draftKey.value = current.value.api_key_masked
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
  </DoctorShell>
</template>
