import { useMemo, useState } from 'react'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import { useEvents } from '../lib/useEvents'
import { Avatar, Empty, ModeBadge, StatusBadge, useToast } from '../components/ui'
import type { RunKind } from '../lib/types'

const KINDS: { v: RunKind; label: string }[] = [
  { v: 'all', label: 'Everything (update profile, search, apply)' },
  { v: 'cycle', label: 'Search & apply only' },
  { v: 'update', label: 'Update Naukri profile only' },
  { v: 'search', label: 'Search jobs only' },
  { v: 'apply', label: 'Apply to already-found jobs' },
]
const ACTIVE = ['queued', 'running', 'needs_human']

export default function RunPage() {
  const toast = useToast()
  const { data: profiles, reload } = usePoll(api.profiles, 2000)
  const { data: runs, reload: reloadRuns } = usePoll(() => api.runs(), 2000)
  const { events } = useEvents()
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [live, setLive] = useState(false)
  const [kind, setKind] = useState<RunKind>('all')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)

  const byName = useMemo(() => Object.fromEntries((profiles ?? []).map((p) => [p.name, p])), [profiles])
  const toggle = (n: string) => setSelected((s) => { const x = new Set(s); x.has(n) ? x.delete(n) : x.add(n); return x })
  const chosen = [...selected]
  const unapproved = live ? chosen.filter((n) => byName[n]?.dry_run_only) : []
  const canStart = chosen.length > 0 && !busy && (!live || (confirm === 'LIVE' && unapproved.length === 0))

  const start = async () => {
    setBusy(true)
    try {
      const res = await api.startRuns(chosen, kind, !live, live && confirm === 'LIVE')
      toast('ok', `Started ${res.length} run(s) in parallel (${live ? 'LIVE' : 'dry-run'})`)
      setConfirm(''); reload(); reloadRuns()
    } catch (e) { toast('err', (e as Error).message) } finally { setBusy(false) }
  }
  const stop = async (n: string) => { try { await api.stopProfile(n); reload(); reloadRuns() } catch (e) { toast('err', (e as Error).message) } }

  const latestRun = (n: string) => (runs ?? []).find((r) => r.profile === n)
  const active = (profiles ?? []).filter((p) => ACTIVE.includes(p.status) || (latestRun(p.name) && ACTIVE.includes(latestRun(p.name)!.status)))

  if (profiles && profiles.length === 0) return <Empty title="No users yet">Add a user on the Dashboard first.</Empty>
  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-bold">Run</h1>
      <section className="card space-y-4" aria-label="Start runs">
        <fieldset>
          <legend className="label">1. Who should run? <span className="font-normal text-slate-500">(all selected users run at the same time)</span></legend>
          <div className="grid gap-2 sm:grid-cols-2">
            {(profiles ?? []).map((p) => (
              <label key={p.name} className="flex cursor-pointer items-center gap-3 rounded-md border border-slate-200 p-2 dark:border-slate-600">
                <input type="checkbox" checked={selected.has(p.name)} onChange={() => toggle(p.name)} disabled={ACTIVE.includes(p.status)} aria-label={p.display_name || p.name} />
                <Avatar name={p.display_name || p.name} />
                <span className="flex-1 truncate">{p.display_name || p.name}</span>
                <StatusBadge status={p.status} />
              </label>
            ))}
          </div>
          <button className="btn-secondary mt-2" onClick={() => setSelected(new Set((profiles ?? []).filter((p) => !ACTIVE.includes(p.status)).map((p) => p.name)))}>Select all</button>
        </fieldset>
        <div>
          <label className="label" htmlFor="kind">2. What should it do?</label>
          <select id="kind" className="input" value={kind} onChange={(e) => setKind(e.target.value as RunKind)}>{KINDS.map((k) => <option key={k.v} value={k.v}>{k.label}</option>)}</select>
        </div>
        <fieldset>
          <legend className="label">3. Mode</legend>
          <label className="mr-6"><input type="radio" name="mode" checked={!live} onChange={() => setLive(false)} /> <ModeBadge dryRun /> Dry-run (nothing is submitted)</label>
          <label><input type="radio" name="mode" checked={live} onChange={() => setLive(true)} /> <ModeBadge dryRun={false} /> Apply for real</label>
        </fieldset>
        {live && (
          <div className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-900" role="alert">
            <p className="font-semibold">This will submit real job applications for: {chosen.join(', ') || 'nobody selected'}.</p>
            {unapproved.length > 0 && <p className="mt-1">Not approved for live applying: <b>{unapproved.join(', ')}</b>. Approve them first (Dashboard → Edit → Review).</p>}
            <label className="label mt-2" htmlFor="confirm">Type LIVE to confirm</label>
            <input id="confirm" className="input max-w-xs" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
          </div>
        )}
        <button className={live ? 'btn-danger' : 'btn-primary'} disabled={!canStart} onClick={start}>
          {busy ? 'Starting…' : `Start ${chosen.length || ''} run${chosen.length === 1 ? '' : 's'}${live ? ' (LIVE)' : ' (dry-run)'}`}
        </button>
      </section>

      {active.length > 0 && <h2 className="text-lg font-semibold">Running now</h2>}
      <div className="grid gap-4 lg:grid-cols-2">
        {active.map((p) => {
          const r = latestRun(p.name)
          const mine = events.filter((e) => e.profile === p.name).slice(-8).reverse()
          return (
            <article key={p.name} className="card space-y-2" aria-label={`Progress for ${p.name}`}>
              <div className="flex items-center gap-2">
                <Avatar name={p.display_name || p.name} /><b className="flex-1 truncate">{p.display_name || p.name}</b>
                {r && <ModeBadge dryRun={r.dry_run} />}<StatusBadge status={r?.status ?? p.status} />
                <button className="btn-danger" onClick={() => stop(p.name)}>Stop</button>
              </div>
              <div className="h-2 overflow-hidden rounded bg-slate-200 dark:bg-slate-700" role="progressbar" aria-label="Run in progress">
                <div className={`h-full w-1/3 bg-indigo-600 ${r?.status === 'running' ? 'animate-pulse' : ''}`} />
              </div>
              <p className="text-sm">Applied today <b>{p.stats.applied_today}</b> · queued <b>{p.stats.queued}</b> · skipped <b>{p.stats.skipped}</b></p>
              {r?.status === 'needs_human' && <p className="rounded bg-amber-50 p-2 text-sm text-amber-900" role="alert">Solve the CAPTCHA/OTP in the browser window; the run continues by itself. (Headed mode only.)</p>}
              <ul className="space-y-0.5 font-mono text-xs">{mine.map((e) => <li key={e.id} className={e.level === 'ERROR' ? 'text-red-600' : ''}>{e.message}</li>)}</ul>
            </article>
          )
        })}
      </div>
    </div>
  )
}
