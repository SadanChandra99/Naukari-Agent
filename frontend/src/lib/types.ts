export type Status = 'idle' | 'queued' | 'running' | 'needs_human' | 'paused' | 'error' | 'blocked' | 'disabled'
export type RunStatus = 'queued' | 'running' | 'needs_human' | 'done' | 'failed' | 'stopped'
export type RunKind = 'update' | 'search' | 'apply' | 'cycle' | 'all'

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

export interface Stats {
  applied_today: number; applied_total: number; queued: number; skipped: number; failed: number; needs_review: number
  skip_reasons: { reason: string; c: number }[]
  last_run: { kind: string; status: string; detail: string; created_at: string } | null
}
export interface ProfileCard {
  name: string; display_name: string; status: Status; paused: boolean; values: Values; defaulted: string[]
  credentials: { email_set: boolean; password_set: boolean }; stats: Stats; dry_run_only: boolean
}
export interface Run { id: string; profile: string; kind: RunKind; dry_run: boolean; status: RunStatus; detail: string }
export interface AgentEvent { id: number; ts: number; profile: string; type: string; level: string; message: string; data: Record<string, unknown> }
export interface Job { id: number; profile: string; job_id: string; url: string; title: string; company: string; location: string; score: number | null; status: string; reason: string; updated_at: string }
export interface QA { id: number; profile: string; question: string; answer: string | null; source: string; action: string; created_at: string }
export interface CvPreview { name: string; email: string; phone: string; location: string; total_experience_years: number; current_role: string; current_company: string; skills: string[]; keywords: string[]; low_confidence: string[] }
export interface Check { name: string; ok: boolean; fix: string }
