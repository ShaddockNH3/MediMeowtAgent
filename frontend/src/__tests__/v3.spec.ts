import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import PatientIntakeView from '../views/PatientIntakeView.vue'
import DoctorWorkbenchView from '../views/DoctorWorkbenchView.vue'
import * as api from '../api'

function makeRouter(initialPath: string) {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/patient', component: { template: '<div>home</div>' } },
      { path: '/patient/intake/:id?', component: PatientIntakeView },
      { path: '/patient/summary/:id', component: { template: '<div>summary</div>' } },
      { path: '/patient/profile', component: { template: '<div>profile</div>' } },
      { path: '/doctor/queue', component: { template: '<div>queue</div>' } },
      { path: '/doctor/workbench/:id?', component: DoctorWorkbenchView },
      { path: '/doctor/skills', component: { template: '<div>skills</div>' } },
      { path: '/settings/providers', component: { template: '<div>providers</div>' } },
      { path: '/settings/traces', component: { template: '<div>traces</div>' } },
    ],
  })
}

const mockSchema = {
  visit_types: [{ value: 'INITIAL', label: '初诊' }, { value: 'FOLLOWUP', label: '复诊' }],
  prior_med_chips: ['暂未用药'],
  ice_concern_chips: ['想知道严不严重'],
  universal: [],
  by_department: { '皮肤科': [] },
}

describe('v3 API client helpers', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('stores and clears token properly', () => {
    expect(api.getToken()).toBe('')
    api.setToken('abc')
    expect(api.getToken()).toBe('abc')
    api.setToken('')
    expect(api.getToken()).toBe('')
  })

  it('switchSessionDepartment posts to switch-department endpoint', async () => {
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ id: 's1', selected_department: '耳鼻喉科' }), { status: 200 }),
    )
    const res = await api.switchSessionDepartment('s1', '耳鼻喉科')
    expect(res.selected_department).toBe('耳鼻喉科')
    expect(spy.mock.calls[0][0]).toBe('/api/sessions/s1/switch-department')
  })

  it('reopenSession posts to reopen endpoint', async () => {
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ id: 's1', status: 'NEED_FOLLOWUP', reopen_count: 1 }), { status: 200 }),
    )
    const res = await api.reopenSession('s1')
    expect(res.reopen_count).toBe(1)
    expect(spy.mock.calls[0][0]).toBe('/api/sessions/s1/reopen')
  })

  it('submitDoctorFeedback sends category and note', async () => {
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ id: 'fb1', category: 'missed_question', note: '缺诱因' }), { status: 200 }),
    )
    const res = await api.submitDoctorFeedback('s1', 'missed_question', '缺诱因')
    expect(res.category).toBe('missed_question')
    expect(spy.mock.calls[0][0]).toBe('/api/doctor/sessions/s1/feedback')
  })

  it('apiFetch throws ApiError on non-ok response', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: '权限不足' }), { status: 403 }),
    )
    await expect(api.apiFetch('/api/doctor/queue')).rejects.toMatchObject({ status: 403, message: '权限不足' })
  })

  it('ApiError preserves name and status', () => {
    const e = new api.ApiError('出错', 500)
    expect(e.name).toBe('ApiError')
    expect(e.status).toBe(500)
  })
})

describe('PatientIntakeView v3 interactions', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
  })

  function mockSessionLoad(sessionData: Record<string, any>) {
    return vi.spyOn(api, 'apiFetch').mockImplementation(async (path: string) => {
      if (path === '/api/skills') return { items: [{ department: '皮肤科', slug: 'dermatology', aliases: [], required_slots: ['部位', '持续时间'], file: 'x', body: '' }] }
      if (path === '/api/intake/questionnaires') return mockSchema
      if (path === '/api/profiles') return { items: [] }
      if (path.startsWith('/api/sessions/')) return sessionData
      return {}
    })
  }

  it('does NOT auto-submit on first option when >=2 followup questions exist', async () => {
    const streamSpy = vi.spyOn(api, 'streamIntakeMessage').mockResolvedValue(undefined)
    mockSessionLoad({
      id: 's1', code: 'YM-01', selected_department: '皮肤科', suggested_department: '皮肤科',
      status: 'NEED_FOLLOWUP', triage_level: 'GREEN', complexity_tier: 'COMPLEX',
      followup_round: 1, adaptive_max_rounds: 8, flagged_review: false, signed_by: '', summary: '', created_at: '', updated_at: '',
      messages: [
        { id: 'm1', role: 'patient', content: '身上起红疹' },
        {
          id: 'm2', role: 'assistant', content: '再确认两个细节：',
          followup_questions: [
            { slot: '部位', question: '主要长在哪里？', options: ['手臂', '躯干'] },
            { slot: '持续时间', question: '持续多久了？', options: ['1~3 天', '4~7 天'] },
          ],
        },
      ],
      latest_result: { adaptive_max_rounds: 8, complexity_tier: 'COMPLEX', slot_coverage: [] },
    })

    const router = makeRouter('/patient/intake/s1')
    await router.push('/patient/intake/s1')
    await router.isReady()
    const wrapper = mount(PatientIntakeView, { global: { plugins: [router] } })
    await flushPromises()

    expect(wrapper.text()).toContain('第 1 / 8 轮')
    expect(wrapper.text()).toContain('复杂鉴别')

    const btns = wrapper.findAll('button')
    await btns.find(b => b.text() === '手臂')!.trigger('click')
    expect(streamSpy).not.toHaveBeenCalled()

    await btns.find(b => b.text() === '1~3 天')!.trigger('click')
    expect(streamSpy).not.toHaveBeenCalled()

    await btns.find(b => b.text() === '提交本轮回答')!.trigger('click')
    await flushPromises()
    expect(streamSpy).toHaveBeenCalledTimes(1)
    expect(streamSpy.mock.calls[0][1].text).toContain('部位：手臂')
    expect(streamSpy.mock.calls[0][1].text).toContain('持续时间：1~3 天')
  })

  it('auto-submits when only 1 followup question exists', async () => {
    const streamSpy = vi.spyOn(api, 'streamIntakeMessage').mockResolvedValue(undefined)
    mockSessionLoad({
      id: 's2', code: 'YM-02', selected_department: '皮肤科', suggested_department: '皮肤科',
      status: 'NEED_FOLLOWUP', triage_level: 'GREEN', followup_round: 1, adaptive_max_rounds: 4, complexity_tier: 'SIMPLE',
      flagged_review: false, signed_by: '', summary: '', created_at: '', updated_at: '',
      messages: [
        { id: 'm1', role: 'patient', content: '复查' },
        { id: 'm2', role: 'assistant', content: '确认：', followup_questions: [{ slot: '过敏史', question: '有过敏吗？', options: ['无过敏', '有过敏'] }] },
      ],
      latest_result: { adaptive_max_rounds: 4, complexity_tier: 'SIMPLE' },
    })
    const router = makeRouter('/patient/intake/s2')
    await router.push('/patient/intake/s2')
    await router.isReady()
    const wrapper = mount(PatientIntakeView, { global: { plugins: [router] } })
    await flushPromises()

    await wrapper.findAll('button').find(b => b.text() === '无过敏')!.trigger('click')
    await flushPromises()
    expect(streamSpy).toHaveBeenCalledTimes(1)
    expect(streamSpy.mock.calls[0][1].text).toBe('过敏史：无过敏')
  })

  it('renders switch-department card on DEPARTMENT_MISMATCH and calls API', async () => {
    const swSpy = vi.spyOn(api, 'switchSessionDepartment').mockResolvedValueOnce({
      id: 's3', code: 'YM-03', patient_label: '林女士', selected_department: '耳鼻喉科', suggested_department: '耳鼻喉科',
      status: 'IN_PROGRESS', triage_level: 'GREEN', followup_round: 0, flagged_review: false, signed_by: '',
      summary: '', created_at: '', updated_at: '', messages: [{ id: 'm1', role: 'assistant', content: '已转科' }],
    })
    mockSessionLoad({
      id: 's3', code: 'YM-03', selected_department: '心内科', suggested_department: '耳鼻喉科',
      status: 'DEPARTMENT_MISMATCH', triage_level: 'GREEN', followup_round: 0, flagged_review: false,
      signed_by: '', summary: '', created_at: '', updated_at: '',
      messages: [{ id: 'm1', role: 'patient', content: '咽痛三天' }],
      latest_result: { suggested_department: '耳鼻喉科' },
    })
    const router = makeRouter('/patient/intake/s3')
    await router.push('/patient/intake/s3')
    await router.isReady()
    const wrapper = mount(PatientIntakeView, { global: { plugins: [router] } })
    await flushPromises()

    const swBtn = wrapper.findAll('button').find(b => b.text().includes('一键改挂'))
    expect(swBtn).toBeTruthy()
    await swBtn!.trigger('click')
    await flushPromises()
    expect(swSpy).toHaveBeenCalledWith('s3', '耳鼻喉科')
  })

  it('renders reopen button on COMPLETED session and calls reopenSession', async () => {
    const reopenSpy = vi.spyOn(api, 'reopenSession').mockResolvedValueOnce({
      id: 's4', code: 'YM-04', patient_label: '林女士', selected_department: '皮肤科', suggested_department: '皮肤科',
      status: 'NEED_FOLLOWUP', triage_level: 'GREEN', followup_round: 2, reopen_count: 1,
      flagged_review: false, signed_by: '', summary: '', created_at: '', updated_at: '',
      messages: [{ id: 'm1', role: 'patient', content: '红疹' }],
    })
    mockSessionLoad({
      id: 's4', code: 'YM-04', patient_label: '林女士', selected_department: '皮肤科', suggested_department: '皮肤科',
      status: 'COMPLETED', triage_level: 'GREEN', followup_round: 2, reopen_count: 0,
      flagged_review: false, signed_by: '', summary: '', created_at: '', updated_at: '',
      messages: [{ id: 'm1', role: 'patient', content: '红疹' }],
    })
    const router = makeRouter('/patient/intake/s4')
    await router.push('/patient/intake/s4')
    await router.isReady()
    const wrapper = mount(PatientIntakeView, { global: { plugins: [router] } })
    await flushPromises()

    const btn = wrapper.findAll('button').find(b => b.text() === '补充新情况')
    expect(btn).toBeTruthy()
    await btn!.trigger('click')
    await flushPromises()
    expect(reopenSpy).toHaveBeenCalledWith('s4')
  })

  it('hides reopen button once reopen_count reaches 2', async () => {
    mockSessionLoad({
      id: 's5', code: 'YM-05', selected_department: '皮肤科', suggested_department: '皮肤科',
      status: 'COMPLETED', triage_level: 'GREEN', followup_round: 2, reopen_count: 2,
      flagged_review: false, signed_by: '', summary: '', created_at: '', updated_at: '',
      messages: [{ id: 'm1', role: 'patient', content: '红疹' }],
    })
    const router = makeRouter('/patient/intake/s5')
    await router.push('/patient/intake/s5')
    await router.isReady()
    const wrapper = mount(PatientIntakeView, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.findAll('button').find(b => b.text() === '补充新情况')).toBeUndefined()
  })

  it('renders RED banner when triage_level is RED', async () => {
    mockSessionLoad({
      id: 's6', code: 'YM-06', selected_department: '心内科', suggested_department: '急诊科',
      status: 'RED_FLAG_ESCALATED', triage_level: 'RED', followup_round: 0,
      flagged_review: false, signed_by: '', summary: '', created_at: '', updated_at: '',
      messages: [{ id: 'm1', role: 'patient', content: '胸痛冷汗' }],
    })
    const router = makeRouter('/patient/intake/s6')
    await router.push('/patient/intake/s6')
    await router.isReady()
    const wrapper = mount(PatientIntakeView, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('立即前往急诊分诊台')
  })

  it('shows dynamic round label for STANDARD tier', async () => {
    mockSessionLoad({
      id: 's7', code: 'YM-07', selected_department: '皮肤科', suggested_department: '皮肤科',
      status: 'NEED_FOLLOWUP', triage_level: 'GREEN', followup_round: 2, adaptive_max_rounds: 6, complexity_tier: 'STANDARD',
      flagged_review: false, signed_by: '', summary: '', created_at: '', updated_at: '',
      messages: [{ id: 'm1', role: 'patient', content: '皮疹' }],
      latest_result: { adaptive_max_rounds: 6, complexity_tier: 'STANDARD' },
    })
    const router = makeRouter('/patient/intake/s7')
    await router.push('/patient/intake/s7')
    await router.isReady()
    const wrapper = mount(PatientIntakeView, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('第 2 / 6 轮')
    expect(wrapper.text()).toContain('常规初诊')
  })
})

describe('DoctorWorkbenchView v3 interactions', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
  })

  const mockDocSession = {
    id: 'd1', code: 'YM-D1', patient_label: '林女士', selected_department: '耳鼻喉科',
    suggested_department: '耳鼻喉科', status: 'COMPLETED', triage_level: 'YELLOW',
    triage_sublevel: 'YELLOW_SPECIALTY_URGENT', followup_round: 2, flagged_review: false,
    signed_by: '', summary: '突发耳聋', created_at: '', updated_at: '', doctor_plan: '',
    attachments: [],
    latest_result: {
      evidences: [{ id: '1', kind: 'patient_text', label: '患者原话', content: '左耳突然听不见1天' }],
      soap: {
        chief_complaint: '左耳突发听力下降1天',
        subjective: [{ text: '左耳突然听不见1天', evidence_refs: ['1'], missing: false }],
        pertinent_negatives: [{ text: '无眩晕', evidence_refs: ['1'], missing: false }],
        treatment_history: [], history_summary: [], objective: [], assessment_hints: [],
        plan: '', missing_info: ['既往耳病史'],
      },
    },
  }

  it('displays triage sublevel badge', async () => {
    vi.spyOn(api, 'apiFetch').mockResolvedValueOnce(mockDocSession)
    const router = makeRouter('/doctor/workbench/d1')
    await router.push('/doctor/workbench/d1')
    await router.isReady()
    const wrapper = mount(DoctorWorkbenchView, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('专科急症绿通')
  })

  it('opens feedback panel and submits feedback', async () => {
    vi.spyOn(api, 'apiFetch').mockResolvedValueOnce(mockDocSession)
    const fbSpy = vi.spyOn(api, 'submitDoctorFeedback').mockResolvedValueOnce({ id: 'fb1', category: 'missed_question', note: '漏问耳鸣' })
    const router = makeRouter('/doctor/workbench/d1')
    await router.push('/doctor/workbench/d1')
    await router.isReady()
    const wrapper = mount(DoctorWorkbenchView, { global: { plugins: [router] } })
    await flushPromises()

    await wrapper.findAll('button').find(b => b.text() === '质控反馈')!.trigger('click')
    await wrapper.findAll('button').find(b => b.text() === '漏问关键项')!.trigger('click')
    await wrapper.find('input[placeholder*="补充漏问项"]').setValue('漏问耳鸣')
    await wrapper.findAll('button').find(b => b.text() === '提交反馈')!.trigger('click')
    await flushPromises()
    expect(fbSpy).toHaveBeenCalledWith('d1', 'missed_question', '漏问耳鸣')
  })

  it('prevents signing when Plan is empty', async () => {
    const fetchSpy = vi.spyOn(api, 'apiFetch').mockResolvedValueOnce(mockDocSession)
    const router = makeRouter('/doctor/workbench/d1')
    await router.push('/doctor/workbench/d1')
    await router.isReady()
    const wrapper = mount(DoctorWorkbenchView, { global: { plugins: [router] } })
    await flushPromises()

    await wrapper.findAll('button').find(b => b.text() === '审核并签署')!.trigger('click')
    await flushPromises()
    expect(fetchSpy).toHaveBeenCalledTimes(1)
  })

  it('renders missing_info badge and chief complaint', async () => {
    vi.spyOn(api, 'apiFetch').mockResolvedValueOnce(mockDocSession)
    const router = makeRouter('/doctor/workbench/d1')
    await router.push('/doctor/workbench/d1')
    await router.isReady()
    const wrapper = mount(DoctorWorkbenchView, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('左耳突发听力下降1天')
    expect(wrapper.text()).toContain('既往耳病史')
  })

  it('toggles flag review via API', async () => {
    const fetchSpy = vi.spyOn(api, 'apiFetch')
      .mockResolvedValueOnce(mockDocSession)
      .mockResolvedValueOnce({ flagged_review: true })
    const router = makeRouter('/doctor/workbench/d1')
    await router.push('/doctor/workbench/d1')
    await router.isReady()
    const wrapper = mount(DoctorWorkbenchView, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '标记待核实')!.trigger('click')
    await flushPromises()
    expect(fetchSpy).toHaveBeenLastCalledWith('/api/doctor/sessions/d1/flag', { method: 'POST' })
  })

  it('signs note when Plan is filled', async () => {
    const fetchSpy = vi.spyOn(api, 'apiFetch')
      .mockResolvedValueOnce(mockDocSession)
      .mockResolvedValueOnce({ ...mockDocSession, status: 'SIGNED', doctor_plan: '安排纯音测听' })
    const router = makeRouter('/doctor/workbench/d1')
    await router.push('/doctor/workbench/d1')
    await router.isReady()
    const wrapper = mount(DoctorWorkbenchView, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.find('textarea').setValue('安排纯音测听')
    await wrapper.findAll('button').find(b => b.text() === '审核并签署')!.trigger('click')
    await flushPromises()
    expect(fetchSpy).toHaveBeenLastCalledWith('/api/doctor/sessions/d1/sign', {
      method: 'POST',
      body: JSON.stringify({ plan: '安排纯音测听' }),
    })
  })

  it('renders cancellation button in feedback panel', async () => {
    vi.spyOn(api, 'apiFetch').mockResolvedValueOnce(mockDocSession)
    const router = makeRouter('/doctor/workbench/d1')
    await router.push('/doctor/workbench/d1')
    await router.isReady()
    const wrapper = mount(DoctorWorkbenchView, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '质控反馈')!.trigger('click')
    expect(wrapper.text()).toContain('标注草稿质量')
    await wrapper.findAll('button').find(b => b.text() === '取消')!.trigger('click')
    expect(wrapper.text()).not.toContain('标注草稿质量')
  })
})
