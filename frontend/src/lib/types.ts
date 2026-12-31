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
export type Phase = 'starting' | 'idle' | 'waiting_next_round' | 'profile_refresh' | 'searching' | 'evaluating' | 'applying' | 'answering_questions'
  | 'company_site_apply' | 'early_access_interest' | 'nvites' | 'verifying_applied' | 'paused' | 'blocked' | 'outside_active_hours' | 'needs_you'
export interface JobRef { id: string; title: string; company: string; url: string }
export interface Now { phase: Phase; label: string; detail: string; job: JobRef | null; step: string; since: number; elapsed_s: number; level: Why['level']; next_run_at: number | null }
export interface TodayCounts { applied: number; skipped: number; failed: number; waiting: number; early_access: number }
export interface ProfileCard {
  now?: Record<Platform, Now>; today?: Record<Platform, TodayCounts>
  name: string; display_name: string; status: Status; status_naukri: Status; status_linkedin: Status; by_platform: Record<Platform, PlatformStats>; why?: Record<Platform, Why>; paused: boolean; gmail_connected?: boolean; gmail?: { status: GmailStatus; method: '' | 'imap' | 'browser' }; values: Values; defaulted: string[]
  credentials: { email_set: boolean; password_set: boolean; linkedin_email_set: boolean; linkedin_password_set: boolean }; stats: Stats
}
export interface Run { id: string; profile: string; platform: Platform; kind: RunKind; status: RunStatus; detail: string }
export interface AgentEvent { id: number; ts: number; profile: string; type: string; level: string; message: string; data: Record<string, unknown> }
export interface Job { id: number; profile: string; platform: Platform; job_id: string; url: string; title: string; company: string; location: string; score: number | null; status: string; reason: string; updated_at: string }
export interface ReasonJob extends Job { reason_code: string; reason_label: string; detail: string; created_at: string }
export type BoardTab = 'applied' | 'waiting' | 'skipped' | 'failed' | 'company_site' | 'queued'
export interface BoardResponse { total: number; jobs: ReasonJob[]; counts: Record<BoardTab, number>; limit: number; offset: number }
export interface BoardQuery { profile?: string; platform?: Platform; tab?: BoardTab; reason_code?: string; q?: string; range?: string; limit?: number; offset?: number }
export interface ActivityRow { id: number; profile: string; platform: string; ts: number; type: string; level: string; message: string; job_id: string | null; reason_code: string | null; reason_label: string; data: Record<string, unknown> }
export type FeedGroup = '' | 'profile' | 'search' | 'apply' | 'questions' | 'early_access' | 'company_site' | 'ai' | 'gmail' | 'errors'
export interface ReasonCount { code: string; label: string; n: number }
export interface Summary {
  range: 'today' | '7d' | '30d'; counts: Record<BoardTab, number>; skip_reasons: ReasonCount[]; failure_reasons: ReasonCount[]; review_reasons: ReasonCount[]
  applied_per_day: { day: string; n: number }[]; early_access_shared: number; claude: ClaudeStatus | null
}
export interface AttentionItem { kind: 'question' | 'captcha' | 'gmail' | 'profile_fact' | 'login' | 'company_site' | 'ai'; profile: string; display_name: string; platform: string
  level: 'error' | 'warn' | 'info'; title: string; text: string; action: string; link: string; count: number; job: string }
export interface Attention { count: number; blocking: number; items: AttentionItem[] }
export interface JobTimeline { job: ReasonJob; timeline: ActivityRow[]; questions: { id: number; question: string; options: string[]; status: string }[]; next: string[] }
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

export interface ClaudeStatus {
  mode: 'local' | 'bridge' | 'missing'; path: string; used_today: number; daily_limit: number; bridge_token_set: boolean
  agent_used_today?: number; agent_limit?: number | null; resets_at?: string
}

export type GmailStatus = 'connected' | 'not_connected' | 'expired'
export interface GmailInfo { connected: boolean; status: GmailStatus; method: '' | 'imap' | 'browser' }
export interface GmailTest { ok: boolean; status: GmailStatus; error?: string; message?: string; latest?: { subject: string; sender: string } | null }
export interface AccountsInfo { values: Record<string, string>; secrets: Record<string, boolean>; sources: Record<string, string> }

export interface MachineSettings {
  values: Record<string, string | boolean | number | string[]>
  saved: string[]
  claude_cli?: ClaudeStatus
  secrets: Record<string, boolean>
  detected_timezone: string
  headless_locked: boolean
  restart_needed?: boolean
}
