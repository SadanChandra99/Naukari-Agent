import type { AccountsInfo, ActivityRow, Attention, BoardQuery, BoardResponse, FeedGroup, JobTimeline, Summary, GmailInfo, GmailTest, ClaudeStatus, MachineSettings, AgentEvent, AutoKind, Platform, QuestionsResponse, VisibilityResponse, AutoStatus, Check, CvPreview, FieldSchema, Job, ProfileCard, QA, Run, RunKind, Values } from './types'

const TOKEN_KEY = 'naukri_agent_token'
export const getToken = (): string => localStorage.getItem(TOKEN_KEY) || ''
export const setToken = (t: string): void => localStorage.setItem(TOKEN_KEY, t.trim())
/** One-click start opens http://host:port/#token=...; keep the token and remove it from the address bar (a #fragment is never sent to the server). */
export function adoptTokenFromUrl(): void {
  const m = /[#&]token=([^&]+)/.exec(window.location.hash)
  if (!m) return
  setToken(decodeURIComponent(m[1]))
  window.history.replaceState(null, '', window.location.pathname + window.location.search)
}
export const clearToken = (): void => localStorage.removeItem(TOKEN_KEY)

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

type Listener = () => void
const unauthorized = new Set<Listener>()
export const onUnauthorized = (fn: Listener): (() => void) => { unauthorized.add(fn); return () => unauthorized.delete(fn) }

function detail(body: unknown, fallback: string): string {
  const d = (body as { detail?: unknown })?.detail
  if (typeof d === 'string') return d
  if (Array.isArray(d)) return d.map((e: { loc?: unknown[]; msg?: string }) => `${(e.loc ?? []).slice(1).join('.')}: ${e.msg}`).join('; ')
  return fallback
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${getToken()}`)
  if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  let res: Response
  try {
    res = await fetch(`/api/v1${path}`, { ...init, headers })
  } catch {
    throw new ApiError(0, 'Cannot reach the backend. Is start-backend.sh running?')
  }
  if (res.status === 401) { unauthorized.forEach((f) => f()); throw new ApiError(401, 'Wrong or missing access token') }
  if (res.status === 204) return undefined as T
  const body = await res.json().catch(() => null)
  if (!res.ok) throw new ApiError(res.status, detail(body, res.statusText))
  return body as T
}

const json = (method: string, body?: unknown): RequestInit => ({ method, body: body === undefined ? undefined : JSON.stringify(body) })
const form = (file: File, extra: Record<string, string> = {}): RequestInit => {
  const f = new FormData(); f.append('file', file); Object.entries(extra).forEach(([k, v]) => f.append(k, v))
  return { method: 'POST', body: f }
}

export const api = {
  health: () => fetch('/api/v1/health').then((r) => r.ok),
  check: () => request<Check[]>('/system/check'),
  schema: () => request<FieldSchema[]>('/schema/params'),
  settings: () => request<MachineSettings>('/settings'),
  saveSettings: (values: Record<string, unknown>, secrets: Record<string, string> = {}) =>
    request<MachineSettings>('/settings', json('PUT', { values, secrets })),
  testLlm: () => request<{ ok: boolean; provider: string; reply?: string; error?: string; claude_cli?: ClaudeStatus }>('/settings/llm/test', json('POST')),
  deleteSecret: (name: string) => request<void>(`/settings/secrets/${name}`, json('DELETE')),
  profiles: () => request<ProfileCard[]>('/profiles'),
  profile: (n: string) => request<ProfileCard>(`/profiles/${n}`),
  createProfile: (name: string, display_name = '') => request<ProfileCard>('/profiles', json('POST', { name, display_name })),
  fromCv: (file: File) => request<ProfileCard>('/profiles/from-cv', form(file)),
  previewCv: (file: File) => request<CvPreview>('/cv/preview', form(file)),
  updateProfile: (n: string, values: Values) => request<ProfileCard>(`/profiles/${n}`, json('PUT', values)),
  deleteProfile: (n: string) => request<{ deleted: string }>(`/profiles/${n}`, json('DELETE')),
  setCredentials: (n: string, email: string, password: string, platform: Platform = 'naukri') =>
    request<void>(`/profiles/${n}/credentials`, json('PUT', { email, password, platform })),
  pause: (n: string) => request(`/profiles/${n}/pause`, json('POST')),
  resume: (n: string) => request(`/profiles/${n}/resume`, json('POST')),
  resetBreaker: (n: string, platform?: Platform) => request(`/profiles/${n}/reset-breaker${platform ? `?platform=${platform}` : ''}`, json('POST')),
  startRuns: (profiles: string[] | 'all', kind: RunKind) =>
    request<Run[]>('/runs', json('POST', { profiles, kind })),
  visibility: (n: string) => request<VisibilityResponse>(`/profiles/${n}/visibility`),
  applyVisibility: (n: string, body: { headline?: string; summary?: string; skills?: string[]; keywords?: string[] }) =>
    request<{ applied: string[] }>(`/profiles/${n}/visibility/apply`, json('POST', body)),
  auto: () => request<AutoStatus>('/auto'),
  startAuto: (profiles: string[], interval_minutes: number, kind: AutoKind) =>
    request<AutoStatus>('/auto/start', json('POST', { profiles, interval_minutes, kind })),
  stopAuto: () => request<AutoStatus>('/auto/stop', json('POST')),
  runs: (profile?: string) => request<Run[]>(`/runs${profile ? `?profile=${encodeURIComponent(profile)}` : ''}`),
  stopRun: (id: string) => request<Run>(`/runs/${id}/stop`, json('POST')),
  stopProfile: (n: string, platform?: Platform) => request<{ stopped: boolean }>(`/profiles/${n}/stop${platform ? `?platform=${platform}` : ''}`, json('POST')),
  questions: (profile?: string) => request<QuestionsResponse>(`/questions${profile ? `?profile=${encodeURIComponent(profile)}` : ''}`),
  answerQuestion: (id: number, answer: string, remember: 'job' | 'always') => request<{ requeued: boolean }>(`/questions/${id}/answer`, json('POST', { answer, remember })),
  skipQuestion: (id: number) => request<{ skipped: boolean }>(`/questions/${id}/skip`, json('POST')),
  jobs: (profile?: string, status?: string, platform?: Platform) => {
    const q = new URLSearchParams(); if (profile) q.set('profile', profile); if (status) q.set('status', status); if (platform) q.set('platform', platform)
    return request<Job[]>(`/jobs?${q}`)
  },
  board: (q: BoardQuery) => {
    const p = new URLSearchParams(); Object.entries(q).forEach(([k, v]) => { if (v !== undefined && v !== '') p.set(k, String(v)) })
    return request<BoardResponse>(`/jobs/board?${p}`)
  },
  activity: (o: { profile?: string; platform?: Platform; group?: FeedGroup; before?: number; limit?: number } = {}) => {
    const p = new URLSearchParams(); Object.entries(o).forEach(([k, v]) => { if (v) p.set(k, String(v)) })
    return request<ActivityRow[]>(`/activity?${p}`)
  },
  summary: (range: 'today' | '7d' | '30d', profile?: string, platform?: Platform) => {
    const p = new URLSearchParams({ range }); if (profile) p.set('profile', profile); if (platform) p.set('platform', platform)
    return request<Summary>(`/summary?${p}`)
  },
  attention: (profile?: string) => request<Attention>(`/attention${profile ? `?profile=${encodeURIComponent(profile)}` : ''}`),
  jobTimeline: (id: number) => request<JobTimeline>(`/jobs/${id}/timeline`),
  retryJob: (id: number) => request<{ requeued: boolean }>(`/jobs/${id}/retry`, json('POST')),
  ignoreJob: (id: number) => request<{ ignored: boolean }>(`/jobs/${id}/ignore`, json('POST')),
  gmail: (n: string) => request<GmailInfo>(`/profiles/${n}/gmail`),
  testGmail: (n: string) => request<GmailTest>(`/profiles/${n}/test-gmail`, json('POST')),
  accounts: (n: string) => request<AccountsInfo>(`/profiles/${n}/accounts`),
  saveAccounts: (n: string, values: Record<string, string>, secrets: Record<string, string>, clear: string[]) =>
    request<AccountsInfo>(`/profiles/${n}/accounts`, json('PUT', { values, secrets, clear })),
  connectGmail: (n: string) => request<{ started: boolean }>(`/profiles/${n}/connect-gmail`, json('POST')),
  teach: (n: string, job_id: string) => request<{ started: boolean; url: string }>(`/profiles/${n}/teach`, json('POST', { job_id })),
  qa: (profile?: string) => request<QA[]>(`/qa${profile ? `?profile=${encodeURIComponent(profile)}` : ''}`),
  addCustomAnswer: (n: string, match: string, answer: string) => request(`/profiles/${n}/custom-answers`, json('POST', { match, answer })),
  logs: (n: string) => request<AgentEvent[]>(`/profiles/${n}/logs?lines=100`),
  async downloadCsv(profile?: string): Promise<void> {
    const res = await fetch(`/api/v1/jobs.csv${profile ? `?profile=${encodeURIComponent(profile)}` : ''}`, { headers: { Authorization: `Bearer ${getToken()}` } })
    if (!res.ok) throw new ApiError(res.status, 'export failed')
    const a = document.createElement('a'); a.href = URL.createObjectURL(await res.blob()); a.download = 'jobs.csv'; a.click(); URL.revokeObjectURL(a.href)
  },
}
