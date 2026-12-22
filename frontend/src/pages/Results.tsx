import { useState } from 'react'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import { Empty, useToast } from '../components/ui'
import type { Job, QA } from '../lib/types'

const TABS = ['applied', 'skipped', 'all', 'answers'] as const
type Tab = (typeof TABS)[number]
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

function Jobs({ rows, q }: { rows: Job[]; q: string }) {
  const f = rows.filter((j) => !q || `${j.title} ${j.company} ${j.reason} ${j.location}`.toLowerCase().includes(q.toLowerCase()))
  if (!f.length) return <Empty title="Nothing here yet">Jobs appear after a run.</Empty>
  return (
    <div className="overflow-auto"><table className="w-full text-left text-sm">
      <thead className="border-b text-xs uppercase text-slate-500"><tr><th className="p-2">User</th><th>Job</th><th>Company</th><th>Location</th><th>Score</th><th>Status</th><th>Why</th><th>When</th></tr></thead>
      <tbody>{f.map((j) => (
        <tr key={j.id} className="border-b border-slate-100 dark:border-slate-700">
          <td className="p-2">{j.profile}</td>
          <td>{/^https?:\/\//.test(j.url) ? <a className="text-indigo-600 underline" href={j.url} target="_blank" rel="noreferrer noopener">{j.title}</a> : j.title}</td>
          <td>{j.company}</td><td>{j.location}</td><td>{j.score ?? ''}</td><td>{j.status}</td><td className="max-w-xs truncate" title={j.reason}>{j.reason}</td><td>{j.updated_at?.slice(0, 16).replace('T', ' ')}</td>
        </tr>))}</tbody>
    </table></div>
  )
}

function Answers({ rows }: { rows: QA[] }) {
  const toast = useToast()
  const [open, setOpen] = useState<number | null>(null)
  const [match, setMatch] = useState('')
  const [answer, setAnswer] = useState('')
  const save = async (r: QA) => {
    try { await api.addCustomAnswer(r.profile, match, answer); toast('ok', `Saved: ${r.profile} will always answer this way`); setOpen(null) } catch (e) { toast('err', (e as Error).message) }
  }
  if (!rows.length) return <Empty title="No answers yet">Every question the agent answers is listed here, with its source.</Empty>
  return (
    <ul className="space-y-2">
      {rows.map((r) => (
        <li key={r.id} className="card text-sm">
          <p><b>{r.profile}</b> · {r.created_at?.slice(0, 16).replace('T', ' ')} · <span className={r.source === 'default' || r.source === 'llm-low' ? 'font-semibold text-amber-700' : 'text-slate-500'}>source: {r.source}</span></p>
          <p className="mt-1">Q: {r.question}</p><p>A: <b>{r.answer ?? '(none)'}</b></p>
          {open === r.id ? (
            <div className="mt-2 space-y-2">
              <label className="label" htmlFor={`m${r.id}`}>When the question matches (pattern)</label>
              <input id={`m${r.id}`} className="input" value={match} onChange={(e) => setMatch(e.target.value)} />
              <label className="label" htmlFor={`a${r.id}`}>Always answer</label>
              <input id={`a${r.id}`} className="input" value={answer} onChange={(e) => setAnswer(e.target.value)} />
              <button className="btn-primary" disabled={!match || !answer} onClick={() => save(r)}>Save permanent answer</button>{' '}
              <button className="btn-secondary" onClick={() => setOpen(null)}>Cancel</button>
            </div>
          ) : <button className="btn-secondary mt-2" onClick={() => { setOpen(r.id); setMatch(esc(r.question.slice(0, 60))); setAnswer(r.answer ?? '') }}>Make this a permanent answer…</button>}
        </li>
      ))}
    </ul>
  )
}

export default function Results() {
  const [tab, setTab] = useState<Tab>('applied')
  const [profile, setProfile] = useState('')
  const [q, setQ] = useState('')
  const toast = useToast()
  const { data: profiles } = usePoll(api.profiles, 15000)
  const { data: jobs } = usePoll(() => (tab === 'answers' ? Promise.resolve([] as Job[]) : api.jobs(profile || undefined, tab === 'all' ? undefined : tab)), 5000)
  const { data: qa } = usePoll(() => (tab === 'answers' ? api.qa(profile || undefined) : Promise.resolve([] as QA[])), 5000)
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-bold">Results</h1>
        <label className="sr-only" htmlFor="pf">User</label>
        <select id="pf" className="input w-auto" value={profile} onChange={(e) => setProfile(e.target.value)}>
          <option value="">All users</option>{(profiles ?? []).map((p) => <option key={p.name} value={p.name}>{p.display_name || p.name}</option>)}
        </select>
        {tab !== 'answers' && <input className="input w-56" aria-label="Filter" placeholder="Filter…" value={q} onChange={(e) => setQ(e.target.value)} />}
        <button className="btn-secondary ml-auto" onClick={() => api.downloadCsv(profile || undefined).catch((e) => toast('err', e.message))}>Export CSV</button>
      </div>
      <div role="tablist" className="flex gap-2">
        {TABS.map((t) => <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? 'btn-primary' : 'btn-secondary'} onClick={() => setTab(t)}>{t === 'answers' ? 'Answers given' : t[0].toUpperCase() + t.slice(1)}</button>)}
      </div>
      {tab === 'answers' ? <Answers rows={qa ?? []} /> : <Jobs rows={jobs ?? []} q={q} />}
    </div>
  )
}
