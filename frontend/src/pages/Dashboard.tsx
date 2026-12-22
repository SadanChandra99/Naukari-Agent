import { Link, useNavigate } from 'react-router-dom'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import { useEvents } from '../lib/useEvents'
import { Avatar, Empty, ModeBadge, StatusBadge, useToast } from '../components/ui'
import type { ProfileCard } from '../lib/types'

const ACTIVE = ['queued', 'running', 'needs_human']

function Card({ p, onChange }: { p: ProfileCard; onChange: () => void }) {
  const toast = useToast()
  const busy = ACTIVE.includes(p.status)
  const act = async (fn: () => Promise<unknown>, ok: string) => {
    try { await fn(); toast('ok', ok); onChange() } catch (e) { toast('err', (e as Error).message) }
  }
  const noCreds = !p.credentials.email_set || !p.credentials.password_set
  return (
    <article className="card flex flex-col gap-3" aria-label={`Profile ${p.display_name}`}>
      <div className="flex items-center gap-3">
        <Avatar name={p.display_name || p.name} />
        <div className="min-w-0 flex-1">
          <h2 className="truncate font-semibold">{p.display_name || p.name}</h2>
          <p className="truncate text-xs text-slate-500">{p.name}</p>
        </div>
        <StatusBadge status={p.paused && !busy ? 'paused' : p.status} />
      </div>
      <dl className="grid grid-cols-3 gap-2 text-center text-sm">
        <div><dt className="text-xs text-slate-500">Applied today</dt><dd className="text-xl font-bold">{p.stats.applied_today}</dd></div>
        <div><dt className="text-xs text-slate-500">Total applied</dt><dd className="text-xl font-bold">{p.stats.applied_total}</dd></div>
        <div><dt className="text-xs text-slate-500">Queued</dt><dd className="text-xl font-bold">{p.stats.queued}</dd></div>
      </dl>
      <p className="text-xs text-slate-500">
        {p.stats.last_run ? `Last run: ${p.stats.last_run.kind} - ${p.stats.last_run.status}` : 'Never run yet'}
        {p.dry_run_only && <> · <span className="font-medium text-sky-700 dark:text-sky-300">dry-run only (not approved)</span></>}
      </p>
      {noCreds && <p className="rounded bg-amber-50 p-2 text-xs text-amber-900" role="alert">Naukri login missing. <Link className="underline" to={`/users/${p.name}/edit`}>Add it</Link> before running.</p>}
      <div className="mt-auto flex flex-wrap gap-2">
        {busy
          ? <button className="btn-danger" onClick={() => act(() => api.stopProfile(p.name), 'Stopped')}>Stop</button>
          : <button className="btn-primary" disabled={noCreds} onClick={() => act(() => api.startRuns([p.name], 'all', true), 'Started (dry-run)')}>Start (dry-run)</button>}
        {p.paused
          ? <button className="btn-secondary" onClick={() => act(() => api.resume(p.name), 'Resumed')}>Resume schedule</button>
          : <button className="btn-secondary" onClick={() => act(() => api.pause(p.name), 'Paused')}>Pause schedule</button>}
        <Link className="btn-secondary" to={`/users/${p.name}/edit`}>Edit</Link>
        {p.status === 'blocked' && <button className="btn-secondary" onClick={() => act(() => api.resetBreaker(p.name), 'Block timer reset')}>Reset block timer</button>}
      </div>
    </article>
  )
}

export default function Dashboard() {
  const nav = useNavigate()
  const { data: profiles, error, reload } = usePoll(api.profiles, 3000)
  const { data: runs } = usePoll(() => api.runs(), 3000)
  const { data: checks } = usePoll(api.check, 30000)
  const { events, connected } = useEvents()
  const anyLive = (runs ?? []).some((r) => ACTIVE.includes(r.status) && !r.dry_run)
  const bad = (checks ?? []).filter((c) => !c.ok)

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-bold">Dashboard</h1>
        <ModeBadge dryRun={!anyLive} />
        <span className={`text-xs ${connected ? 'text-emerald-600' : 'text-amber-600'}`}>{connected ? '● live' : '○ reconnecting…'}</span>
        <div className="ml-auto flex gap-2">
          <button className="btn-secondary" onClick={() => nav('/run')} disabled={!profiles?.length}>Run several users…</button>
          <Link className="btn-primary" to="/users/new">+ Add user</Link>
        </div>
      </div>
      {error && <p className="card text-red-600" role="alert">{error}</p>}
      {bad.length > 0 && (
        <div className="card border-amber-300 bg-amber-50 text-sm text-amber-900" role="alert">
          <p className="font-semibold">Setup needed</p>
          <ul className="list-disc pl-5">{bad.map((c) => <li key={c.name}>{c.name}: {c.fix}</li>)}</ul>
        </div>
      )}
      {profiles && profiles.length === 0 && (
        <Empty title="Welcome! Let's add your first user">
          <ol className="mx-auto mt-2 max-w-md list-decimal space-y-1 pl-6 text-left">
            <li>Click <b>Add user</b> and upload a CV (or type the details).</li>
            <li>Enter the Naukri email and password.</li>
            <li>Pick your CTC, notice period and locations.</li>
            <li>Press <b>Start (dry-run)</b> to watch what it would apply to, then go live when you are happy.</li>
          </ol>
          <Link className="btn-primary mt-4" to="/users/new">Add your first user</Link>
        </Empty>
      )}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{profiles?.map((p) => <Card key={p.name} p={p} onChange={reload} />)}</div>
      <section className="card" aria-label="Live activity">
        <h2 className="mb-2 font-semibold">Live activity</h2>
        <ul className="max-h-72 space-y-1 overflow-auto font-mono text-xs">
          {events.length === 0 && <li className="text-slate-500">Nothing yet. Start a run to see what the agent does.</li>}
          {[...events].reverse().map((e) => (
            <li key={e.id} className={e.level === 'ERROR' ? 'text-red-600' : e.type === 'apply' ? 'font-semibold text-emerald-700 dark:text-emerald-400' : ''}>
              {new Date(e.ts * 1000).toLocaleTimeString()} <b>[{e.profile}]</b> {e.message}
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}
