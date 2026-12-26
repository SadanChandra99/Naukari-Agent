import { useState } from 'react'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import { useEvents } from '../lib/useEvents'
import { Avatar, Empty, StatusBadge, useToast } from '../components/ui'
import ScheduleBanner from '../components/ScheduleBanner'
import { intervalMinutes, humanInterval, type IntervalUnit } from '../lib/validate'
import type { AutoKind, Platform, ProfileCard, RunKind, Status } from '../lib/types'

type Site = Platform | 'both'
const SITE_TABS: { id: Site; label: string }[] = [{ id: 'naukri', label: 'Naukri' }, { id: 'linkedin', label: 'LinkedIn' }, { id: 'both', label: 'Naukri + LinkedIn' }]
const KINDS: Record<Site, { v: RunKind; label: string }[]> = {
  naukri: [
    { v: 'all', label: 'Everything (update profile, search, apply)' },
    { v: 'cycle', label: 'Search & apply only' },
    { v: 'update', label: 'Update Naukri profile only' },
    { v: 'search', label: 'Search jobs only' },
    { v: 'apply', label: 'Apply to already-found jobs' },
    { v: 'visibility', label: 'Analyse profile visibility (read-only)' },
  ],
  linkedin: [{ v: 'linkedin', label: 'Search & apply on LinkedIn' }],
  both: [{ v: 'both', label: 'Search & apply on Naukri and LinkedIn at the same time' }],
}
const DEFAULT_KIND: Record<Site, RunKind> = { naukri: 'all', linkedin: 'linkedin', both: 'both' }
const DEFAULT_REPEAT: Record<Site, AutoKind> = { naukri: 'cycle', linkedin: 'linkedin', both: 'both' }
const ACTIVE = ['queued', 'running', 'needs_human']
const siteLabel = (p: Platform) => (p === 'linkedin' ? 'LinkedIn' : 'Naukri')
const liReady = (p: ProfileCard) => Boolean(p.values.li_enabled) && p.credentials.linkedin_email_set && p.credentials.linkedin_password_set
const isBusy = (p: ProfileCard, site: Site): boolean => {
  const n = ACTIVE.includes(p.status_naukri), l = ACTIVE.includes(p.status_linkedin)
  return site === 'naukri' ? n : site === 'linkedin' ? l : n || (liReady(p) && l)
}
const statusFor = (p: ProfileCard, site: Site): Status => (site === 'linkedin' ? p.status_linkedin : site === 'naukri' ? p.status_naukri : p.status)
// who can be ticked on this tab: LinkedIn needs LinkedIn switched on with a saved login
const eligible = (p: ProfileCard, site: Site) => (site === 'linkedin' ? liReady(p) : true)

export default function RunPage() {
  const toast = useToast()
  const { data: profiles, reload } = usePoll(api.profiles, 2000)
  const { data: runs, reload: reloadRuns } = usePoll(() => api.runs(), 2000)
  const { data: auto, reload: reloadAuto } = usePoll(api.auto, 4000)
  const { events } = useEvents()
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [site, setSite] = useState<Site>('naukri')
  const [kind, setKind] = useState<RunKind>('all')
  const [busy, setBusy] = useState(false)
  const [every, setEvery] = useState('10')
  const [unit, setUnit] = useState<IntervalUnit>('minutes')
  const [repeatKind, setRepeatKind] = useState<AutoKind>('cycle')
  const pickSite = (t: Site) => { setSite(t); setKind(DEFAULT_KIND[t]); setRepeatKind(DEFAULT_REPEAT[t]); setSelected(new Set()) }
  const iv = intervalMinutes(every, unit, auto?.min_interval_minutes, auto?.max_interval_minutes)

  const toggle = (n: string) => setSelected((s) => { const x = new Set(s); x.has(n) ? x.delete(n) : x.add(n); return x })
  const chosen = [...selected]
  const canStart = chosen.length > 0 && !busy

  const start = async () => {
    setBusy(true)
    try {
      const res = await api.startRuns(chosen, kind)
      toast('ok', `Started ${res.length} run(s) in parallel`)
      reload(); reloadRuns()
    } catch (e) { toast('err', (e as Error).message) } finally { setBusy(false) }
  }
  const startRepeat = async () => {
    setBusy(true)
    try {
      await api.startAuto(chosen, iv.minutes, repeatKind)
      toast('ok', `Repeat schedule on: every ${humanInterval(iv.minutes)} (first round starts now)`)
      reload(); reloadRuns(); reloadAuto()
    } catch (e) { toast('err', (e as Error).message) } finally { setBusy(false) }
  }
  const stop = async (n: string, platform: Platform) => { try { await api.stopProfile(n, platform); reload(); reloadRuns() } catch (e) { toast('err', (e as Error).message) } }

  const byName = Object.fromEntries((profiles ?? []).map((p) => [p.name, p]))
  const activeRuns = (runs ?? []).filter((r) => ACTIVE.includes(r.status) && byName[r.profile])  // one panel per (user, site)

  if (profiles && profiles.length === 0) return <Empty title="No users yet">Add a user on the Dashboard first.</Empty>
  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-bold">Run</h1>
      <section className="card space-y-4" aria-label="Start runs">
        <div role="tablist" aria-label="Site" className="flex flex-wrap gap-2">
          {SITE_TABS.map((t) => (
            <button key={t.id} role="tab" aria-selected={site === t.id} className={site === t.id ? 'btn-primary' : 'btn-secondary'} onClick={() => pickSite(t.id)}>{t.label}</button>
          ))}
        </div>
        <fieldset>
          <legend className="label">1. Who should run? <span className="font-normal text-slate-500">(all selected users run at the same time{site === 'both' ? ', and each on both sites side by side' : ''})</span></legend>
          <div className="grid gap-2 sm:grid-cols-2">
            {(profiles ?? []).map((p) => (
              <label key={p.name} className="flex cursor-pointer items-center gap-3 rounded-md border border-slate-200 p-2 dark:border-slate-600">
                <input type="checkbox" checked={selected.has(p.name)} onChange={() => toggle(p.name)} disabled={isBusy(p, site) || !eligible(p, site)} aria-label={p.display_name || p.name} />
                <Avatar name={p.display_name || p.name} />
                <span className="flex-1 truncate">{p.display_name || p.name}{!eligible(p, site) && <span className="ml-2 text-xs text-slate-500">(LinkedIn is off or has no login)</span>}</span>
                <StatusBadge status={statusFor(p, site)} />
              </label>
            ))}
          </div>
          <button className="btn-secondary mt-2" onClick={() => setSelected(new Set((profiles ?? []).filter((p) => !isBusy(p, site) && eligible(p, site)).map((p) => p.name)))}>Select all</button>
        </fieldset>
        <div>
          <label className="label" htmlFor="kind">2. What should it do?</label>
          <select id="kind" className="input" value={kind} onChange={(e) => setKind(e.target.value as RunKind)}>{KINDS[site].map((k) => <option key={k.v} value={k.v}>{k.label}</option>)}</select>
        </div>
        <p className="text-sm text-slate-600 dark:text-slate-300">Runs always apply for real.</p>
        <button className="btn-danger" disabled={!canStart} onClick={start}>
          {busy ? 'Starting…' : `Start ${chosen.length || ''} run${chosen.length === 1 ? '' : 's'} (applying for real)`}
        </button>
      </section>

      <ScheduleBanner auto={auto} onChange={reloadAuto} />
      <section className="card space-y-3" aria-label="Repeat schedule">
        <h2 className="text-lg font-semibold">Or: repeat automatically</h2>
        <p className="text-sm text-slate-600 dark:text-slate-300">
          Uses the users and mode chosen above. Every round it searches for new jobs and applies, then waits and does it again, until you stop it.
          A user whose previous round is still running is skipped that round.
        </p>
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label className="label" htmlFor="every">Run again every</label>
            <div className="flex gap-2">
              <input id="every" className="input w-24" inputMode="numeric" value={every} onChange={(e) => setEvery(e.target.value)} aria-invalid={!!iv.error} aria-describedby="every-err" />
              <select className="input w-28" aria-label="Unit" value={unit} onChange={(e) => setUnit(e.target.value as IntervalUnit)}>
                <option value="minutes">minutes</option><option value="hours">hours</option>
              </select>
            </div>
          </div>
          <div className="flex flex-wrap gap-1" aria-label="Quick choices">
            {[['10', 'minutes'], ['15', 'minutes'], ['30', 'minutes'], ['1', 'hours'], ['2', 'hours'], ['6', 'hours']].map(([n, u]) => (
              <button key={n + u} type="button" className="btn-secondary" onClick={() => { setEvery(n); setUnit(u as IntervalUnit) }}>{n} {u === 'hours' ? 'h' : 'min'}</button>
            ))}
          </div>
        </div>
        <p id="every-err" className="text-sm text-red-600" role={iv.error ? 'alert' : undefined}>{iv.error}</p>
        <div>
          <label className="label" htmlFor="rk">What to repeat</label>
          <select id="rk" className="input" value={repeatKind} onChange={(e) => setRepeatKind(e.target.value as AutoKind)}>
            <option value="cycle">Naukri: search &amp; apply</option>
            <option value="all">Naukri: refresh the profile, then search &amp; apply</option>
            <option value="linkedin">LinkedIn: search &amp; apply</option>
            <option value="both">Naukri + LinkedIn: search &amp; apply</option>
          </select>
        </div>
        <button className="btn-danger" disabled={!canStart || !!iv.error || !!auto?.active} onClick={startRepeat}>
          {auto?.active ? 'Schedule already on (stop it first)' : `Start repeating every ${iv.error ? '…' : humanInterval(iv.minutes)} (applying for real)`}
        </button>
      </section>

      {activeRuns.length > 0 && <h2 className="text-lg font-semibold">Running now ({activeRuns.length})</h2>}
      <div className="grid gap-4 lg:grid-cols-2">
        {activeRuns.map((r) => {
          const p = byName[r.profile]
          const st = p.by_platform[r.platform]
          const mine = events.filter((e) => e.profile === r.profile && (!e.data?.platform || e.data.platform === r.platform)).slice(-8).reverse()
          return (
            <article key={r.id} className="card space-y-2" aria-label={`Progress for ${r.profile} on ${siteLabel(r.platform)}`}>
              <div className="flex items-center gap-2">
                <Avatar name={p.display_name || p.name} /><b className="flex-1 truncate">{p.display_name || p.name} <span className="font-normal text-slate-500">· {siteLabel(r.platform)}</span></b>
                <StatusBadge status={r.status} />
                <button className="btn-danger" onClick={() => stop(r.profile, r.platform)}>Stop</button>
              </div>
              <div className="h-2 overflow-hidden rounded bg-slate-200 dark:bg-slate-700" role="progressbar" aria-label="Run in progress">
                <div className={`h-full w-1/3 bg-indigo-600 ${r.status === 'running' ? 'animate-pulse' : ''}`} />
              </div>
              <p className="text-sm">Applied today <b>{st.applied_today}</b> · queued <b>{st.queued}</b> · skipped <b>{st.skipped}</b>{st.needs_input > 0 && <> · waiting for you <b>{st.needs_input}</b></>}</p>
              {r.status === 'needs_human' && <p className="rounded bg-amber-50 p-2 text-sm text-amber-900" role="alert">Finish the security check (CAPTCHA / code) in the {siteLabel(r.platform)} browser window; the run continues by itself. (Headed mode only.)</p>}
              <ul className="space-y-0.5 font-mono text-xs">{mine.map((e) => <li key={e.id} className={e.level === 'ERROR' ? 'text-red-600' : ''}>{e.message}</li>)}</ul>
            </article>
          )
        })}
      </div>
    </div>
  )
}
