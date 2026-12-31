import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import ReasonChip from './ReasonChip'
import JobDrawer from './JobDrawer'
import type { BoardTab, Platform } from '../lib/types'

const TABS: { id: BoardTab; label: string }[] = [
  { id: 'applied', label: 'Applied' }, { id: 'waiting', label: 'Waiting for you' }, { id: 'skipped', label: 'Skipped' },
  { id: 'failed', label: 'Failed' }, { id: 'company_site', label: 'Company-site' }, { id: 'queued', label: 'Queued' },
]
const PAGE = 15

/** Every job the agent met, by outcome: reason chip + plain sentence, filters, pagination, and a drawer with the job's own timeline. */
export default function JobsBoard({ profiles, tab, reason, onTab }: { profiles: string[]; tab: BoardTab; reason: string; onTab: (t: BoardTab, reason?: string) => void }) {
  const [profile, setProfile] = useState('')
  const [platform, setPlatform] = useState<'' | Platform>('')
  const [q, setQ] = useState('')
  const [typed, setTyped] = useState('')
  const [range, setRange] = useState('')
  const [offset, setOffset] = useState(0)
  const [open, setOpen] = useState<number>()
  useEffect(() => { const t = setTimeout(() => setQ(typed), 250); return () => clearTimeout(t) }, [typed])  // one request per pause in typing
  useEffect(() => setOffset(0), [tab, reason, profile, platform, q, range])
  const { data, error, reload } = usePoll(() => api.board({ profile, platform: platform || undefined, tab, reason_code: reason, q, range, limit: PAGE, offset }), 5000)
  useEffect(() => { reload() }, [reload, tab, reason, profile, platform, q, range, offset])  // a changed filter loads at once, not at the next poll
  const counts = data?.counts
  return (
    <section className="card space-y-3" aria-label="Jobs board">
      <div role="tablist" aria-label="Job outcome" className="flex flex-wrap gap-1">
        {TABS.map((t) => (
          <button key={t.id} role="tab" aria-selected={tab === t.id} className={tab === t.id ? 'btn-primary' : 'btn-secondary'} onClick={() => onTab(t.id)}>
            {t.label}{counts ? ` (${counts[t.id]})` : ''}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <input className="input max-w-[14rem]" aria-label="Search jobs" placeholder="Search title, company, reason" value={typed} onChange={(e) => setTyped(e.target.value)} />
        <select className="input max-w-[10rem]" aria-label="User" value={profile} onChange={(e) => setProfile(e.target.value)}>
          <option value="">All users</option>{profiles.map((p) => <option key={p} value={p}>{p}</option>)}
        </select>
        <select className="input max-w-[9rem]" aria-label="Site" value={platform} onChange={(e) => setPlatform(e.target.value as '' | Platform)}>
          <option value="">Both sites</option><option value="naukri">Naukri</option><option value="linkedin">LinkedIn</option>
        </select>
        <select className="input max-w-[9rem]" aria-label="Date range" value={range} onChange={(e) => setRange(e.target.value)}>
          <option value="">Any time</option><option value="today">Today</option><option value="7d">7 days</option><option value="30d">30 days</option>
        </select>
        {reason && <button className="rounded-full bg-indigo-100 px-2 py-0.5 text-xs text-indigo-900" onClick={() => onTab(tab, '')} aria-label="Clear the reason filter">Reason: {reason.replace(/_/g, ' ')} ×</button>}
      </div>
      {error && !data && <p className="text-sm text-amber-800" role="alert">Cannot load jobs: {error}</p>}
      {data && data.jobs.length === 0 && <p className="text-sm text-slate-500">{reason || q ? 'No jobs match these filters.' : 'No jobs in this tab yet.'}</p>}
      {data && data.jobs.length > 0 && (
        <ul className="divide-y divide-slate-100 text-sm dark:divide-slate-700">
          {data.jobs.map((j) => (
            <li key={j.id} className="py-2">
              <button className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 text-left" onClick={() => setOpen(j.id)} aria-label={`Details for ${j.title} at ${j.company}`}>
                <b className="min-w-0">{j.title || 'Untitled'}</b><span>{j.company}</span><span className="text-xs text-slate-500">{j.location}</span>
                {j.score != null && <span className="text-xs text-slate-500">score {Math.round(j.score)}</span>}
                <ReasonChip code={j.reason_code} label={j.reason_label} />
                <span className="ml-auto text-xs text-slate-500">{j.profile} · {j.platform === 'linkedin' ? 'LinkedIn' : 'Naukri'} · {j.updated_at?.slice(0, 16).replace('T', ' ')}</span>
              </button>
              {j.reason && <p className="mt-0.5 text-xs text-slate-600 dark:text-slate-300">{j.reason}</p>}
            </li>
          ))}
        </ul>
      )}
      {data && data.total > PAGE && (
        <nav className="flex items-center gap-2 text-xs" aria-label="Pages">
          <button className="btn-secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
          <span>{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}</span>
          <button className="btn-secondary" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
        </nav>
      )}
      {open !== undefined && <JobDrawer id={open} onClose={() => setOpen(undefined)} onChanged={reload} />}
    </section>
  )
}
