import type {
  ConvertResultItem,
  DocumentContent,
  DocumentsResponse,
  IngestState,
  PromptState,
  AnswerTraceResponse,
  SourceItem,
  SourcesResponse,
} from './types'

const BASE = '/v1/admin'

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message)
  }
}

type UnauthorizedHandler = () => void
let onUnauthorized: UnauthorizedHandler = () => {}

export function setUnauthorizedHandler(handler: UnauthorizedHandler) {
  onUnauthorized = handler
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${BASE}${path}`, { credentials: 'same-origin', ...init })
  } catch {
    throw new ApiError('Нет связи с сервером', 0)
  }

  if (response.status === 401 && path !== '/login' && !path.startsWith('/password/')) {
    onUnauthorized()
  }
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`
    try {
      const body = await response.json()
      if (typeof body?.detail === 'string') detail = body.detail
    } catch {
      /* body is not JSON */
    }
    throw new ApiError(detail, response.status)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

function json(method: string, body?: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  }
}

export const api = {
  login: (username: string, password: string) =>
    request<{ username: string }>('/login', json('POST', { username, password })),
  forgotPassword: (email: string) =>
    request<{ detail: string }>('/password/forgot', json('POST', { email })),
  resetPassword: (token: string, password: string) =>
    request<{ detail: string }>('/password/reset', json('POST', { token, password })),
  logout: () => request<void>('/logout', { method: 'POST' }),
  me: () => request<{ username: string }>('/me'),

  sources: () => request<SourcesResponse>('/sources'),
  upload(file: File, overwrite = false) {
    const form = new FormData()
    form.append('file', file)
    form.append('overwrite', String(overwrite))
    return request<SourceItem>('/sources', { method: 'POST', body: form })
  },
  deleteSource: (name: string) =>
    request<{ deleted: string[] }>(`/sources?name=${encodeURIComponent(name)}`, { method: 'DELETE' }),
  convert: (name?: string) =>
    request<{ results: ConvertResultItem[] }>('/convert', json('POST', { name: name ?? null })),

  documents: () => request<DocumentsResponse>('/documents'),
  document: (name: string) =>
    request<DocumentContent>(`/documents/content?name=${encodeURIComponent(name)}`),
  saveDocument: (name: string, content: string) =>
    request<DocumentContent>('/documents/content', json('PUT', { name, content })),
  deleteDocument: (name: string) =>
    request<{ deleted: string[] }>(`/documents?name=${encodeURIComponent(name)}`, { method: 'DELETE' }),
  ingestState: () => request<IngestState>('/ingest'),
  startIngest: () => request<IngestState>('/ingest', { method: 'POST' }),

  prompt: () => request<PromptState>('/prompt'),
  savePrompt: (content: string, note: string) =>
    request<PromptState>('/prompt', json('PUT', { content, note })),
  activatePrompt: (versionId: string) =>
    request<PromptState>('/prompt/activate', json('POST', { version_id: versionId })),
  restoreDefaultPrompt: () => request<PromptState>('/prompt/restore-default', { method: 'POST' }),

  widget: () => request<WidgetSettings>('/widget'),
  saveWidget: (body: WidgetSettings) => request<WidgetSettings>('/widget', json('PUT', body)),

  questions: () => request<{ items: StarterQuestion[] }>('/questions'),
  addQuestion: (text: string) => request<StarterQuestion>('/questions', json('POST', { text })),
  updateQuestion: (id: number, text: string) =>
    request<StarterQuestion>(`/questions/${id}`, json('PUT', { text })),
  deleteQuestion: (id: number) => request<void>(`/questions/${id}`, { method: 'DELETE' }),

  skills: () => request<{ items: SkillItem[] }>('/skills'),
  createSkill: (body: SkillWriteBody) => request<SkillItem>('/skills', json('POST', body)),
  updateSkill: (id: number, body: SkillWriteBody) =>
    request<SkillItem>(`/skills/${id}`, json('PATCH', body)),
  deleteSkill: (id: number) => request<void>(`/skills/${id}`, { method: 'DELETE' }),
  seedSkills: () => request<{ created: SkillItem[]; count: number }>('/skills/seed', { method: 'POST' }),
  previewSkills: (question: string) =>
    request<{ question: string; skills: SkillMatch[] }>('/skills/preview', json('POST', { question })),
  setSkillEnabled: (id: number, enabled: boolean) =>
    request<SkillItem>(`/skills/${id}`, json('PATCH', { enabled })),

  careSettings: () => request<CareSettings>('/care/settings'),
  saveCareSettings: (body: Partial<CareSettings>) =>
    request<CareSettings>('/care/settings', json('PATCH', body)),
  careMockStart: () => request<CareMockSession>('/care/mock/start', json('POST')),
  careProfiles: (limit = 50, offset = 0) =>
    request<CareProfileList>(`/care/profiles?limit=${limit}&offset=${offset}`),
  careProfile: (id: number) => request<CareProfileDetail>(`/care/profiles/${id}`),
  careMockMessage: (chatId: string, text: string) =>
    request<{ ok: boolean; session_id: string; message_id: number }>(
      '/care/mock/message',
      json('POST', { chat_id: chatId, text }),
    ),

  sessions: (before?: string, channel?: string) => {
    const params = new URLSearchParams()
    if (before) params.set('before', before)
    if (channel) params.set('channel', channel)
    const query = params.toString()
    return request<SessionList>(`/sessions${query ? `?${query}` : ''}`)
  },
  session: (id: string) => request<SessionTranscript>(`/sessions/${encodeURIComponent(id)}`),
  trace: (sessionId: string, messageId: number) =>
    request<AnswerTraceResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/messages/${messageId}/trace`,
    ),

  agentGrants: () => request<{ items: AgentGrantItem[] }>('/agent-grants'),
  createAgentGrant: (body: AgentGrantCreateBody) =>
    request<AgentGrantIssued>('/agent-grants', json('POST', body)),
  revokeAgentGrant: (id: string) =>
    request<void>(`/agent-grants/${encodeURIComponent(id)}`, { method: 'DELETE' }),
}

export type AgentGrantScope = 'quality:read' | 'quality:propose' | 'quality:evaluate'
export type AgentGrantStatus = 'pending_claim' | 'active' | 'expired' | 'revoked'

export interface AgentGrantConstraints {
  session_id?: string
  message_id?: number
  incident_id?: string
  channel?: string
}

export interface AgentGrantCreateBody {
  reason: string
  scopes: AgentGrantScope[]
  constraints?: AgentGrantConstraints
}

export interface AgentGrantItem {
  id: string
  tenant_id: number
  issued_by: string
  reason: string
  scopes: AgentGrantScope[]
  constraints: AgentGrantConstraints
  status: AgentGrantStatus
  claim_expires_at: string
  token_expires_at: string | null
  claim_used_at: string | null
  revoked_at: string | null
  created_at: string
}

export interface AgentGrantIssued extends AgentGrantItem {
  claim_code: string
  claim_ttl_minutes: number
  token_ttl_minutes: number
}

export interface StarterQuestion {
  id: number
  text: string
}

export interface SkillItem {
  id: number
  name: string
  title: string
  type: string
  activation: string
  description: string
  body: string
  priority: number
  sticky_turns: number
  enabled: boolean
  retrieval_boost: string[]
  query_hints: string[]
  allowed_tools: string[]
  config: Record<string, unknown>
  examples: string[]
}

export interface SkillWriteBody {
  name?: string
  title?: string
  type?: string
  activation?: string
  description?: string
  body?: string
  priority?: number
  sticky_turns?: number
  enabled?: boolean
  retrieval_boost?: string[]
  query_hints?: string[]
  allowed_tools?: string[]
  config?: Record<string, unknown>
  examples?: string[]
}

export interface SkillMatch {
  name: string
  title: string
  type: string
  score: number
  sticky: boolean
}

export interface CareSettings {
  enabled: boolean
  nudge_enabled: boolean
  contact_ask_enabled: boolean
  outreach_enabled: boolean
  shadow_mode: boolean
  intro_text: string
  welcome_text: string
  sms_enabled: boolean
  sms_sender: string
  max_nudges_per_session: number
  contact_ask_cooldown_days: number
}

export interface CareMockSession {
  ok: boolean
  session_id: string
  profile_id: number
  thread_id: number
  chat_id: string
  token: string
  deep_link: string
}

export interface CareContactView {
  channel: string
  value: string
  normalized: string
  status: string
  source: string
  verified_at: string
}

export interface CareConsentState {
  profile_storage: boolean
  care_messaging: Record<string, boolean>
}

export interface CareProfileSummary {
  id: number
  name: string
  role: string
  status: string
  preferred_channel: string
  last_activity_at: string
  contact_asked_at: string
  paused_until: string
  card_version: number
  summary: string
  digest: string
  channels: string[]
  contacts: CareContactView[]
  consent_state: CareConsentState
}

export interface CareConsentEvent {
  scope: string
  channel: string
  granted: boolean
  source: string
  text_version: string
  created_at: string
  revoked_at: string
}

export interface CareProfileSession {
  session_id: string
  linked_at: string
  linked_by: string
}

export interface CareProfileDetail extends CareProfileSummary {
  consents: CareConsentEvent[]
  sessions: CareProfileSession[]
}

export interface CareProfileList {
  items: CareProfileSummary[]
  total: number
  limit: number
  offset: number
}

export interface SessionDeliverySummary {
  last_status: string
  failed_count: number
  last_kind: string
}

export interface SessionSummary {
  session_id: string
  created_at: string
  updated_at: string
  preview: string
  message_count: number
  channels: string[]
  last_channel: string
  delivery: SessionDeliverySummary
}

export interface SessionList {
  items: SessionSummary[]
  next_before: string | null
}

export interface SessionDelivery {
  status: string
  kind: string
  external_message_id: string
  error: string
  care_message_id: number | null
}

export interface SessionTranscriptMessage {
  id: number
  role: string
  content: string
  sources: { index?: number; title?: string; url?: string | null }[]
  created_at: string
  channel: string
  trace_available?: boolean
  delivery: SessionDelivery
}

export interface SessionTranscript {
  session_id: string
  created_at: string
  updated_at: string
  topic: string
  channels: string[]
  profile_id: number | null
  messages: SessionTranscriptMessage[]
}

export interface WidgetSettings {
  title: string
  description: string
  primary_color: string
  show_sources: boolean
  greeting: string
  auto_open_enabled: boolean
  auto_open_delay_seconds: number
  voice_enabled: boolean
  voice_available?: boolean
  disclaimer: string
  legal_notes: string
  position: string
  variant: string
  logo_url: string
  origin: string
  snippet: string
  open_button_snippet: string
}

async function platformRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/v1/platform${path}`, { credentials: 'same-origin', ...init })
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`
    try {
      const body = await response.json()
      if (typeof body?.detail === 'string') detail = body.detail
    } catch {
      /* not json */
    }
    throw new ApiError(detail, response.status)
  }
  return (await response.json()) as T
}

export interface PlatformTenant {
  id: number
  slug: string
  name: string
  email: string
  phone: string
  status: string
  documents: number
  disk_bytes: number
  questions_7d: number
  tokens_7d: number
  questions_today: number
  tokens_today: number
  errors_today: number
  anomalies: string[]
}

export interface OnboardingLead {
  id: number
  name: string
  phone: string
  email: string
  step: string
  email_verified_at: string
  created_at: string
  expired: boolean
  sandbox_grants: number
  last_sandbox_at: string
}

export const platformApi = {
  login: (username: string, password: string) =>
    platformRequest<{ username: string }>('/login', json('POST', { username, password })),
  tenants: () => platformRequest<{ items: PlatformTenant[] }>('/tenants'),
  approve: (id: number) => platformRequest<{ status: string }>(`/tenants/${id}/approve`, { method: 'POST' }),
  reject: (id: number) => platformRequest<{ status: string }>(`/tenants/${id}/reject`, { method: 'POST' }),
  setEnabled: (id: number, enabled: boolean) =>
    platformRequest<{ status: string }>(`/tenants/${id}/enabled`, json('POST', { enabled })),
  onboarding: () => platformRequest<{ items: OnboardingLead[] }>('/onboarding'),
  sendSandbox: (id: number) =>
    platformRequest<{ status: string; email: string; sandbox_admin_url: string; index_ready: boolean }>(
      `/onboarding/${id}/sandbox`,
      { method: 'POST' },
    ),
  gigachat: () =>
    platformRequest<{
      model: string
      scope: string
      questions_7d: number
      tokens_7d: number
      balance: unknown
      balance_note: string
      alerts: string[]
    }>('/gigachat'),
}
