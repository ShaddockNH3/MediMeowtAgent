<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { HeartPulse, ShieldCheck } from 'lucide-vue-next'
import { apiFetch, setToken, type UserInfo } from '../api'
import { useAppStore } from '../stores/app'

const route = useRoute()
const router = useRouter()
const store = useAppStore()

const mode = ref<'login' | 'register'>(route.query.mode === 'register' && route.query.role !== 'doctor' ? 'register' : 'login')
const role = ref<'patient' | 'doctor'>(route.query.role === 'doctor' ? 'doctor' : 'patient')
const account = ref('')
const displayName = ref('')
const password = ref('')
const loading = ref(false)
const errMsg = ref('')

function switchRole(r: 'patient' | 'doctor') {
  role.value = r
  if (r === 'doctor') mode.value = 'login'
  account.value = ''
  displayName.value = ''
  password.value = ''
  errMsg.value = ''
}

function switchMode(m: 'login' | 'register') {
  mode.value = m
  account.value = ''
  displayName.value = ''
  password.value = ''
  errMsg.value = ''
}

function fillDemo(targetRole: 'patient' | 'doctor') {
  role.value = targetRole
  mode.value = 'login'
  account.value = targetRole === 'doctor' ? 'D-1001' : '13800000001'
  password.value = 'medmind123'
  errMsg.value = ''
}

function goAfterAuth(userRole: string) {
  const next = route.query.next as string | undefined
  if (next && next.startsWith('/')) {
    if (userRole !== 'doctor' && (next.startsWith('/doctor') || next.startsWith('/settings'))) {
      router.push('/patient')
      return
    }
    router.push(next)
    return
  }
  router.push(userRole === 'doctor' ? '/doctor/queue' : '/patient')
}

async function onSubmit() {
  const trimmedAccount = account.value.trim()
  if (!trimmedAccount) {
    errMsg.value = role.value === 'doctor' ? '请输入医生工号' : '请输入手机号或账号'
    return
  }
  if (!password.value) {
    errMsg.value = '请输入密码'
    return
  }
  if (mode.value === 'register' && password.value.length < 6) {
    errMsg.value = '密码长度至少为 6 位'
    return
  }

  loading.value = true
  errMsg.value = ''
  try {
    if (mode.value === 'register') {
      const data = await apiFetch<{ token: string; user: UserInfo }>('/api/auth/register', {
        method: 'POST',
        body: JSON.stringify({
          account: trimmedAccount,
          display_name: displayName.value.trim(),
          password: password.value,
        }),
      })
      setToken(data.token)
      store.user = data.user
      store.showToast(`注册成功，欢迎 ${data.user.name}`)
      goAfterAuth(data.user.role)
      return
    }
    const data = await apiFetch<{ token: string; user: UserInfo }>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ account: trimmedAccount, password: password.value, role: role.value }),
    })
    setToken(data.token)
    store.user = data.user
    goAfterAuth(data.user.role)
  } catch (e: any) {
    errMsg.value = e.message || '操作失败'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="min-h-screen bg-[#fcfaf8] p-3 sm:p-6 max-w-[1200px] mx-auto grid grid-cols-1 lg:grid-cols-2 gap-6 items-stretch">
    <div class="hidden lg:flex flex-col justify-between bg-[#f9f4f1] rounded-[36px] p-10">
      <button
        type="button"
        class="inline-flex items-center gap-2 border-none bg-transparent text-[#28030f] font-semibold text-[17px] cursor-pointer w-fit"
        @click="router.push('/')"
      >
        <HeartPulse class="w-5 h-5" />
        <span>MedMind</span>
      </button>
      <div>
        <h2 class="text-[32px] font-normal tracking-[-0.03em] leading-[1.25] m-0 mb-3">常规门诊<br />预问诊与审核工作台</h2>
        <p class="text-[14.5px] text-[#755760] max-w-[380px] leading-[1.7] m-0">
          面向非急诊普通门诊预约与候诊场景，需登录后使用以保证会话留存与医患权限隔离。如遇急性胸痛、呼吸困难等急症，请直接前往急诊或拨打 120。
        </p>
      </div>
      <div class="flex items-center gap-2 text-[12.5px] text-[#755760]">
        <ShieldCheck class="w-4 h-4" />外发模型前自动脱敏姓名、手机号与证件号
      </div>
    </div>

    <div class="flex items-center justify-center p-2 sm:p-6">
      <div class="card-mm w-full max-w-[400px] p-6 sm:p-8">
        <button
          type="button"
          class="lg:hidden inline-flex items-center gap-2 border-none bg-transparent text-[#28030f] font-semibold text-[16px] cursor-pointer p-0 mb-5"
          @click="router.push('/')"
        >
          <HeartPulse class="w-5 h-5" />
          <span>MedMind</span>
        </button>

        <h1 class="text-[24px] font-medium tracking-[-0.02em] m-0 mb-1.5">{{ mode === 'login' ? '登录' : '注册患者账号' }}</h1>
        <p class="text-[13.5px] text-[#755760] m-0 mb-5">
          {{ role === 'doctor' ? '医生账号由院内分配，不支持自助注册。' : '请先选择身份并填写账号信息。' }}
        </p>

        <div class="flex bg-[#f9f4f1] p-1.5 rounded-[16px] gap-1 mb-5">
          <button
            type="button"
            class="flex-1 py-2 rounded-[12px] text-[13.5px] font-medium border-none cursor-pointer"
            :class="role === 'patient' ? 'bg-[#28030f] text-[#f9f4f1]' : 'bg-transparent text-[#755760]'"
            @click="switchRole('patient')"
          >
            患者
          </button>
          <button
            type="button"
            class="flex-1 py-2 rounded-[12px] text-[13.5px] font-medium border-none cursor-pointer"
            :class="role === 'doctor' ? 'bg-[#28030f] text-[#f9f4f1]' : 'bg-transparent text-[#755760]'"
            @click="switchRole('doctor')"
          >
            医生
          </button>
        </div>

        <form class="flex flex-col gap-3.5" autocomplete="off" @submit.prevent="onSubmit">
          <div class="flex flex-col gap-1.5">
            <label class="text-[13px] font-medium text-[#755760]">{{ role === 'doctor' ? '医生工号' : '手机号 / 账号' }}</label>
            <input
              v-model="account"
              class="input-mm"
              :placeholder="role === 'doctor' ? '请输入医生工号' : '请输入手机号或自定义账号'"
            />
          </div>
          <div v-if="mode === 'register' && role === 'patient'" class="flex flex-col gap-1.5">
            <label class="text-[13px] font-medium text-[#755760]">称呼（选填）</label>
            <input
              v-model="displayName"
              class="input-mm"
              placeholder="用于界面脱敏展示，留空则显示账号后四位"
            />
          </div>
          <div class="flex flex-col gap-1.5">
            <label class="text-[13px] font-medium text-[#755760]">密码</label>
            <input
              v-model="password"
              type="password"
              class="input-mm"
              :placeholder="mode === 'register' ? '至少 6 位字符' : '请输入密码'"
            />
          </div>
          <div v-if="errMsg" class="text-[13px] text-[#b42318] bg-[#fceeed] px-3 py-2 rounded-[10px]">{{ errMsg }}</div>
          <button type="submit" class="btn-mm btn-mm-sun w-full" :disabled="loading">
            {{ loading ? '处理中…' : mode === 'login' ? '登录' : '注册并登录' }}
          </button>
        </form>

        <div v-if="role === 'patient'" class="mt-4 text-center text-[13px] text-[#755760]">
          <button
            type="button"
            class="border-none bg-transparent text-[#28030f] underline cursor-pointer"
            @click="switchMode(mode === 'login' ? 'register' : 'login')"
          >
            {{ mode === 'login' ? '没有账号？注册患者账号' : '已有账号？返回登录' }}
          </button>
        </div>

        <div v-if="mode === 'login'" class="mt-5 pt-4 border-t border-[#f0dfd1] flex flex-wrap items-center justify-between gap-2 text-[12px] text-[#755760]">
          <span>本地演示填充</span>
          <div class="inline-flex gap-2">
            <button type="button" class="border-none bg-transparent text-[#28030f] underline cursor-pointer p-0 text-[12px]" @click="fillDemo('patient')">患者演示</button>
            <span>·</span>
            <button type="button" class="border-none bg-transparent text-[#28030f] underline cursor-pointer p-0 text-[12px]" @click="fillDemo('doctor')">医生演示</button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
