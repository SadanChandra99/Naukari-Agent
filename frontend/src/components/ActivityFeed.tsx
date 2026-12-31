import { useCallback, useDeferredValue, useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import { useEvents } from '../lib/useEvents'
import type { ActivityRow, AgentEvent, FeedGroup, Platform } from '../lib/types'

const GROUPS: { id: FeedGroup; label: string }[] = [
  { id: '', label: 'Everything' }, { id: 'profile', label: 'Profile' }, { id: 'search', label: 'Search' }, { id: 'apply', label: 'Apply' },
  { id: 'questions', label: 'Questions' }, { id: 'early_access', label: 'Early access' }, { id: 'company_site', label: 'Company site' },
  { id: 'ai', label: 'AI' }, { id: 'gmail', label: 'Gmail' }, { id: 'errors', label: 'Errors' },
]
const TYPES: Record<string, FeedGroup> = { update: 'profile', evaluated: 'search', activity: 'search', apply: 'apply', job: 'apply', run: 'apply', qa: 'questions', agent: 'company_site' }
const ICON: Record<string, string> = { update: '📝', evaluated: '🧮', activity: '▶', apply: '📨', job: '📨', run: '🏃', qa: '💬', agent: '🏢', error: '✕', challenge: '🧩', browser: '🌐', auto: '🔁', log: '•' }

export function groupMatches(group: FeedGroup, e: { type: string; level: string; message: string }): boolean {
  if (!group) return true
  const m = e.message.toLowerCase()
  if (group === 'errors') return ['ERROR', 'CRITICAL', 'WARNING'].includes(e.level)
  if (group === 'ai') return /\b(ai |claude|llm)/i.test(e.message)
  if (group === 'gmail') return /mailbox|gmail|verification/.test(m)
  if (group === 'early_access') return /early|interest/.test(m)
  return TYPES[e.type] === group
}

interface Line { key: string; ts: number; profile: string; platform: string; type: string; level: string; message: string; reason: string }
const fromEvent = (e: AgentEvent): Line => ({ key: `e${e.id}`, ts: e.ts, profile: e.profile, platform: String(e.data?.platform ?? ''), type: e.type, level: e.level, message: e.message, reason: '' })
const fromRow = (r: ActivityRow): Line => ({ key: `r${r.id}`, ts: r.ts, profile: r.profile, platform: r.platform, type: r.type, level: r.level, message: r.message, reason: r.reason_label })

/** Live activity: new events stream in over SSE (auto-reconnect), older ones come from the persisted timeline, so history survives a restart. */
export default function ActivityFeed({ profile, site, bothSites }: { profile?: string; site: Platform; bothSites: boolean }) {
  const { events, connected } = useEvents(profile)
  const [group, setGroup] = useState<FeedGroup>('')
  const [paused, setPaused] = useState(false)
  const [frozen, setFrozen] = useState<AgentEvent[]>([])
  const [older, setOlder] = useState<ActivityRow[]>([])
  const [done, setDone] = useState(false)
  const [error, setError] = useState('')
  const platform = bothSites ? undefined : site

  const load = useCallback((before?: number) => {
    api.activity({ profile, platform, group, before, limit: 50 })
      .then((rows) => { setError(''); setDone(rows.length < 50); setOlder((p) => (before ? [...p, ...rows] : rows)) })
      .catch((e: Error) => setError(e.message))
  }, [profile, platform, group])
  useEffect(() => { setOlder([]); setDone(false); load() }, [load])
  useEffect(() => { if (paused) setFrozen(events) }, [paused]) // eslint-disable-line react-hooks/exhaustive-deps

  const live = useDeferredValue(paused ? frozen : events)
  const lines = useMemo(() => {
    const fresh = live.filter((e) => groupMatches(group, e) && (bothSites || !e.data?.platform || e.data.platform === site)).map(fromEvent).reverse()
    const cutoff = fresh.length ? fresh[fresh.length - 1].ts : Infinity
    const hist = older.filter((r) => r.ts < cutoff).map(fromRow)
    return [...fresh, ...hist].slice(0, 400)
  }, [live, older, group, bothSites, site])

  return (
    <section className="card" aria-label="Live activity">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <h2 className="font-semibold">Live activity</h2>
        <span className={`text-xs ${connected ? 'text-emerald-600' : 'text-amber-600'}`}>{connected ? '● live' : '○ reconnecting…'}</span>
        <button className="btn-secondary ml-auto" aria-pressed={paused} onClick={() => setPaused((p) => !p)}>{paused ? 'Resume' : 'Pause'}</button>
      </div>
      <div role="group" aria-label="Filter activity" className="mb-2 flex flex-wrap gap-1">
        {GROUPS.map((g) => <button key={g.id || 'all'} aria-pressed={group === g.id} className={`rounded-full px-2.5 py-0.5 text-xs ${group === g.id ? 'bg-indigo-600 text-white' : 'bg-slate-100 dark:bg-slate-700'}`} onClick={() => setGroup(g.id)}>{g.label}</button>)}
      </div>
      {error && <p className="mb-1 text-xs text-amber-700" role="alert">Older activity could not load: {error}</p>}
      <ul className="max-h-80 space-y-1 overflow-auto text-xs" aria-live={paused ? 'off' : 'polite'}>
        {lines.length === 0 && <li className="text-slate-500">{group ? 'Nothing in this filter yet.' : 'Nothing yet. Start a run to see what the agent does.'}</li>}
        {lines.map((l) => (
          <li key={l.key} className={`flex gap-2 ${l.level === 'ERROR' ? 'text-red-700' : l.level === 'WARNING' ? 'text-amber-700' : ''}`}>
            <span aria-hidden>{ICON[l.type] ?? '•'}</span>
            <time className="shrink-0 text-slate-500" dateTime={new Date(l.ts * 1000).toISOString()}>{new Date(l.ts * 1000).toLocaleTimeString()}</time>
            <span className="min-w-0 flex-1 break-words"><b>[{l.profile}{l.platform ? ` · ${l.platform === 'linkedin' ? 'LinkedIn' : 'Naukri'}` : ''}]</b> {l.message}{l.reason && <i className="ml-1 text-slate-500">({l.reason})</i>}</span>
          </li>
        ))}
      </ul>
      {!done && older.length > 0 && <button className="btn-secondary mt-2" onClick={() => load(older[older.length - 1].id)}>Load older</button>}
    </section>
  )
}
