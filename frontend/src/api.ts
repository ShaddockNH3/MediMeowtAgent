export interface UserInfo {
  id: string
  account?: string
  name: string
  role: 'patient' | 'doctor'
  department?: string
}

export interface SkillItem {
  department: string
  slug: string
  aliases: string[]
  required_slots: string[]
  critical_slots?: string[]
  file: string
  body: string
  is_fallback?: boolean
}

export interface QuestionItem {
  key: string
  label: string
  multi: boolean
  options: string[]
}

export interface QuestionnaireSchema {
  visit_types?: { value: string; label: string }[]
  prior_med_chips?: string[]
  ice_concern_chips?: string[]
  universal: QuestionItem[]
  by_department: Record<string, QuestionItem[]>
}

export interface SlotCoverageItem {
  slot: string
  filled: boolean
  value: string
  source: string
}

export interface AllergyItem {
  substance: string
  reaction: string
  severity: '轻度' | '中度' | '重度' | string
}

export interface MedicationItem {
  name: string
  dose_note: string
}

export interface PatientProfile {
  id: string
  relation: string
  label: string
  sex: string
  birth_date: string
  age_years: number | null
  age_months: number | null
  age_label: string
  height_cm: string
  weight_kg: string
  bmi: number | null
  pregnancy_status: string
  allergy_status: 'UNKNOWN' | 'DENIED' | 'PRESENT'
  allergies: AllergyItem[]
  pmh: string[]
  medications: MedicationItem[]
  family_history: string
  smoking_alcohol: string
  is_default: boolean
  complete_basic: boolean
  completion_pct: number
  updated_at?: string
}

export interface VitalsSnapshot {
  temperature_c?: string | number
  systolic_bp?: string | number
  diastolic_bp?: string | number
  heart_rate?: string | number
  spo2?: string | number
  respiratory_rate?: string | number
  glucose_mmol?: string | number
  weight_kg?: string | number
  measured_at?: string
}

export interface SessionSummary {
  id: string
  code: string
  patient_label: string
  selected_department: string
  suggested_department: string
  status: string
  triage_level: 'GREEN' | 'YELLOW' | 'RED'
  triage_sublevel?: string
  complexity_tier?: 'SIMPLE' | 'STANDARD' | 'COMPLEX'
  adaptive_max_rounds?: number
  slot_coverage_ratio?: number
  summary: string
  followup_round: number
  reopen_count?: number
  flagged_review: boolean
  signed_by: string
  created_at: string
  updated_at: string
  messages?: any[]
  latest_result?: any
  questionnaire?: Record<string, string>
  vitals?: VitalsSnapshot
  visit_type?: 'INITIAL' | 'FOLLOWUP'
  prior_meds?: string
  prior_exams?: string
  ice_concern?: string
  profile_snapshot?: Partial<PatientProfile>
  doctor_plan?: string
  attachments?: { id: string; ev_id: string; filename: string; kind: string; url: string }[]
}

export interface ProviderItem {
  provider_id: string
  name: string
  base_url: string
  api_key_masked: string
  has_key: boolean
  model: string
  enabled: boolean
  redact_pii: boolean
  note: string
}

export type GuardMode = 'off' | 'shadow' | 'dept_only' | 'assist'

export interface GuardConfig {
  mode: GuardMode
  base_url: string
  api_key_masked: string
  has_key: boolean
  model: string
  timeout_s: number
  max_tokens: number
  disable_thinking: boolean
  redact_pii: boolean
}

export interface TraceItem {
  id: string
  request_id: string
  session_id: string
  status: string
  triage_level: string
  provider_used: string
  model_used: string
  total_ms: number
  steps: { step: string; node: string; status: string; elapsed_ms: number; summary: string }[]
  created_at: string
}

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

let unauthorizedHandler: (() => void) | null = null

export function setUnauthorizedHandler(fn: () => void): void {
  unauthorizedHandler = fn
}

export function getToken(): string {
  return localStorage.getItem('medmind_token') || ''
}

export function setToken(t: string): void {
  if (t) localStorage.setItem('medmind_token', t)
  else localStorage.removeItem('medmind_token')
}

export async function apiFetch<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers || {})
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (!(init.body instanceof FormData) && init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const resp = await fetch(path, { ...init, headers })
  if (!resp.ok) {
    let msg = `请求失败 (${resp.status})`
    try {
      const data = await resp.json()
      if (data?.detail) msg = data.detail
    } catch {
      // ignore
    }
    if (resp.status === 401 && unauthorizedHandler && path !== '/api/auth/login') {
      unauthorizedHandler()
    }
    throw new ApiError(msg, resp.status)
  }
  return resp.json() as Promise<T>
}

export async function fetchAttachmentObjectUrl(url: string): Promise<string> {
  const headers = new Headers()
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const resp = await fetch(url, { headers })
  if (!resp.ok) throw new ApiError(`附件加载失败 (${resp.status})`, resp.status)
  const blob = await resp.blob()
  return URL.createObjectURL(blob)
}

export async function streamIntakeMessage(
  sessionId: string,
  payload: {
    text?: string
    questionnaire?: Record<string, string | string[]>
    vitals?: VitalsSnapshot
    visit_type?: 'INITIAL' | 'FOLLOWUP'
    prior_meds?: string
    prior_exams?: string
    ice_concern?: string
    profile_id?: string
    force_complete?: boolean
    attachment_ids?: string[]
    selected_department?: string
    provider_id?: string
  },
  onTrace: (evt: any) => void,
  onResult: (res: any) => void,
): Promise<void> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = getToken()
  if (token) headers['Authorization'] = `Bearer ${token}`

  const resp = await fetch(`/api/sessions/${sessionId}/messages`, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
  })
  if (!resp.ok || !resp.body) {
    if (resp.status === 401 && unauthorizedHandler) unauthorizedHandler()
    throw new ApiError(`发送失败 (${resp.status})`, resp.status)
  }
  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    const chunks = buf.split('\n\n')
    buf = chunks.pop() || ''
    for (const chunk of chunks) {
      let eventType = 'message'
      let dataLine = ''
      for (const line of chunk.split('\n')) {
        if (line.startsWith('event:')) eventType = line.slice(6).trim()
        if (line.startsWith('data:')) dataLine += line.slice(5).trim()
      }
      if (!dataLine) continue
      const parsed = JSON.parse(dataLine)
      if (eventType === 'trace') onTrace(parsed)
      else if (eventType === 'result') onResult(parsed)
      else if (eventType === 'error') throw new Error(parsed.error || 'AI 处理出错')
    }
  }
}

export async function switchSessionDepartment(sessionId: string, targetDepartment: string): Promise<SessionSummary> {
  return apiFetch<SessionSummary>(`/api/sessions/${sessionId}/switch-department`, {
    method: 'POST',
    body: JSON.stringify({ target_department: targetDepartment }),
  })
}

export async function reopenSession(sessionId: string): Promise<SessionSummary> {
  return apiFetch<SessionSummary>(`/api/sessions/${sessionId}/reopen`, {
    method: 'POST',
  })
}

export type FeedbackCategory = 'missed_question' | 'wrong_triage' | 'hallucination' | 'wrong_dept' | 'good_draft'

export async function submitDoctorFeedback(
  sessionId: string,
  category: FeedbackCategory,
  note: string,
): Promise<{ id: string; category: string; note: string }> {
  return apiFetch(`/api/doctor/sessions/${sessionId}/feedback`, {
    method: 'POST',
    body: JSON.stringify({ category, note }),
  })
}
