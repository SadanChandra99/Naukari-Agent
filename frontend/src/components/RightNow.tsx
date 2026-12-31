import { useEffect, useState } from 'react'
import type { Now, Phase } from '../lib/types'

const ICON: Record<Phase, string> = {
  starting: '⏳', idle: '💤', waiting_next_round: '🕒', profile_refresh: '📝', searching: '🔎', evaluating: '🧮', applying: '📨', answering_questions: '💬',
  company_site_apply: '🏢', early_access_interest: '⭐', nvites: '📬', verifying_applied: '✅', paused: '⏸', blocked: '⛔', outside_active_hours: '🌙', needs_you: '🙋',
}
const TONE: Record<Now['level'], string> = {
  ok: 'bg-emerald-50 text-emerald-900 dark:bg-emerald-900/30 dark:text-emerald-100', info: 'bg-slate-50 text-slate-700 dark:bg-slate-700 dark:text-slate-200',
  warn: 'bg-amber-50 text-amber-900', error: 'bg-red-50 text-red-800',
}

export function fmtElapsed(s: number): string {
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`
}

/** "Right now": what the agent is doing for this user on this site (e.g. "Applying: Senior Engineer at Acme, step 3/15 · 40s"). */
export default function RightNow({ now }: { now?: Now }) {
  const [tick, setTick] = useState(0)
  useEffect(() => { const t = setInterval(() => setTick((x) => x + 1), 1000); return () => clearInterval(t) }, [])
  if (!now) return null
  const live = ['starting', 'profile_refresh', 'searching', 'evaluating', 'applying', 'answering_questions', 'company_site_apply', 'early_access_interest', 'nvites', 'verifying_applied'].includes(now.phase)
  const elapsed = live ? Math.max(0, Math.floor(Date.now() / 1000 - now.since)) : now.elapsed_s
  void tick
  const next = now.next_run_at && !live ? ` Next round ${new Date(now.next_run_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}.` : ''
  return (
    <p className={`rounded p-2 text-sm ${TONE[now.level]}`} role="status" aria-label="Right now" data-phase={now.phase}>
      <span aria-hidden>{ICON[now.phase] ?? '•'} </span><b>{now.label}</b>
      {now.job && <>: {now.job.title} at {now.job.company}</>}
      {!now.job && now.detail && <>: {now.detail}</>}
      {now.job && now.detail && now.phase !== 'applying' && <> ({now.detail})</>}
      {now.step && <> · step {now.step}</>}
      {live && <> · {fmtElapsed(elapsed)}</>}
      {next}
    </p>
  )
}
