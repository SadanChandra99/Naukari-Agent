export type Status = 'idle' | 'queued' | 'running' | 'needs_human' | 'paused' | 'error' | 'blocked' | 'disabled'
export type RunStatus = 'queued' | 'running' | 'needs_human' | 'done' | 'failed' | 'stopped'
export type RunKind = 'update' | 'search' | 'apply' | 'cycle' | 'all' | 'visibility' | 'linkedin' | 'both'
export type Platform = 'naukri' | 'linkedin'
export type AutoKind = 'cycle' | 'all' | 'linkedin' | 'both'

export interface FieldSchema {
  key: string
  label: string
  help: string
  type: 'number' | 'integer' | 'boolean' | 'text' | 'list'
  default: unknown
  group: string
  target: 'profile' | 'search' | 'overrides'
  ge?: number
  le?: number
  max_length?: number
}
export type Values = Record<string, unknown>

export interface PlatformStats {
  applied_today: number; applied_total: number; queued: number; skipped: number; failed: number; needs_review: number; needs_input: number
  skip_reasons: { reason: string; c: number }[]
  last_run: { kind: string; status: string; detail: string; created_at: string } | null
}
export interface Stats {
  applied_today: number; applied_total: number; applied_naukri: number; applied_linkedin: number; needs_input: number; queued: number; skipped: number; failed: number; needs_review: number
  skip_reasons: { reason: string; c: number }[]
  last_run: { kind: string; status: string; detail: string; created_at: string } | null
}
export interface Why { level: 'ok' | 'info' | 'warn' | 'error'; text: string; next_run_at: number | null }
export interface ProfileCard {
  name: string; display_name: string; status: Status; status_naukri: Status; status_linkedin: Status; by_platform: Record<Platform, PlatformStats>; why?: Record<Platform, Why>; paused: boolean; gmail_connected?: boolean; values: Values; defaulted: string[]
  credentials: { email_set: boolean; password_set: boolean; linkedin_email_set: boolean; linkedin_password_set: boolean }; stats: Stats
}
export interface Run { id: string; profile: string; platform: Platform; kind: RunKind; status: RunStatus; detail: string }
export interface AgentEvent { id: number; ts: number; profile: string; type: string; level: string; message: string; data: Record<string, unknown> }
export interface Job { id: number; profile: string; platform: Platform; job_id: string; url: string; title: string; company: string; location: string; score: number | null; status: string; reason: string; updated_at: string }
export interface QA { id: number; profile: string; question: string; answer: string | null; source: string; action: string; created_at: string }
export interface CvPreview { name: string; email: string; phone: string; location: string; total_experience_years: number; current_role: string; current_company: string; skills: string[]; keywords: string[]; low_confidence: string[] }
export interface Check { name: string; ok: boolean; fix: string }
export interface AutoStatus {
  active: boolean; min_interval_minutes: number; max_interval_minutes: number
  profiles?: string[]; interval_minutes?: number; kind?: AutoKind
  rounds?: number; started_at?: number; next_run_at?: number
}

export interface VisibilityPlan {
  profile: string; generated_at: string; coverage_pct: number; llm_polished: boolean
  market: { jobs_scanned: number; keywords: string[]; locations: string[]; skills: [string, number][]; titles: [string, number][] }
  featured_skills: { skill: string; market_name: string; share: number }[]
  gaps: { skill: string; share: number }[]
  key_skills: string[]; headline: string; summary: string; search_keywords: string[]; notes: string[]
}
export interface VisibilityResponse { plan: VisibilityPlan | null; can_edit_skills: string[] }

export interface PendingQuestion {
  id: number; profile: string; platform: Platform; job_id: string; job_title: string; company: string; url: string
  question: string; input_type: string; options: string[]; status: 'open' | 'answered' | 'skipped'; answer: string | null; created_at: string
}
export interface QuestionsResponse { open: number; questions: PendingQuestion[] }

export interface MachineSettings {
  values: Record<string, string | boolean | number | string[]>
  saved: string[]
  claude_cli?: { mode: 'local' | 'bridge' | 'missing'; path: string; used_today: number; daily_limit: number; bridge_token_set: boolean }
  secrets: Record<string, boolean>
  detected_timezone: string
  headless_locked: boolean
  restart_needed?: boolean
}
