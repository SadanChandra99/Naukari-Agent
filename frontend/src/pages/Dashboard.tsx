import { useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import { Avatar, Empty, StatusBadge, useToast } from '../components/ui'
import ScheduleBanner from '../components/ScheduleBanner'
import ClaudeUsage from '../components/ClaudeUsage'
import NeedsYouPanel from '../components/NeedsYouPanel'
import RightNow from '../components/RightNow'
import SummaryPanel from '../components/SummaryPanel'
import JobsBoard from '../components/JobsBoard'
import ActivityFeed from '../components/ActivityFeed'
import type { BoardTab, Platform, ProfileCard, Status, Why } from '../lib/types'

const ACTIVE = ['queued', 'running', 'needs_human']
const LIVE = ['starting', 'profile_refresh', 'searching', 'evaluating', 'applying', 'answering_questions', 'company_site_apply', 'early_access_interest', 'nvites', 'verifying_applied']
const SITES: { id: Platform; label: string }[] = [{ id: 'naukri', label: 'Naukri' }, { id: 'linkedin', label: 'LinkedIn' }]
const statusOf = (p: ProfileCard, site: Platform): Status => (site === 'linkedin' ? p.status_linkedin : p.status_naukri)
const liReady = (p: ProfileCard) => Boolean(p.values.li_enabled) && p.credentials.linkedin_email_set && p.credentials.linkedin_password_set
const naukriReady = (p: ProfileCard) => p.credentials.email_set && p.credentials.password_set
const ready = (p: ProfileCard, site: Platform) => (site === 'linkedin' ? liReady(p) : naukriReady(p))

const WHY_STYLE: Record<Why['level'], string> = {
  ok: 'bg-emerald-50 text-emerald-900 dark:bg-emerald-900/30 dark:text-emerald-100',
  info: 'bg-slate-50 text-slate-700 dark:bg-slate-700 dark:text-slate-200',
  warn: 'bg-amber-50 text-amber-900',
  error: 'bg-red-50 text-red-800',
}

function WhyLine({ why }: { why?: Why }) {
  if (!why) return null
  const next = why.next_run_at ? ` Next round: ${new Date(why.next_run_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}.` : ''
  return <p className={`rounded p-2 text-xs ${WHY_STYLE[why.level]}`} role="status" aria-label="Why the agent is not applying">{why.text}{next}</p>
}

function Card({ p, site, onChange }: { p: ProfileCard; site: Platform; onChange: () => void }) {
  const toast = useToast()
  const status = statusOf(p, site)
  const busy = ACTIVE.includes(status)
  const stats = p.by_platform[site]
  const act = async (fn: () => Promise<unknown>, ok: string) => {
    try { await fn(); toast('ok', ok); onChange() } catch (e) { toast('err', (e as Error).message) }
  }
  const liOff = site === 'linkedin' && !p.values.li_enabled
  const noLogin = site === 'linkedin' ? Boolean(p.values.li_enabled) && !liReady(p) : !naukriReady(p)
  const label = site === 'linkedin' ? 'LinkedIn' : 'Naukri'
  return (
    <article className="card flex flex-col gap-3" aria-label={`${label} for ${p.display_name}`}>
      <div className="flex items-center gap-3">
        <Avatar name={p.display_name || p.name} />
        <div className="min-w-0 flex-1">
          <h2 className="truncate font-semibold">{p.display_name || p.name}</h2>
          <p className="truncate text-xs text-slate-500">{p.name}</p>
        </div>
        <StatusBadge status={liOff ? 'disabled' : p.paused && !busy ? 'paused' : status} />
      </div>
      {!liOff && <RightNow now={p.now?.[site]} />}
      {!liOff && !LIVE.includes(p.now?.[site]?.phase ?? '') && <WhyLine why={p.why?.[site]} />}
      {liOff ? (
        <p className="rounded bg-slate-50 p-3 text-sm text-slate-600 dark:bg-slate-700 dark:text-slate-200">
          LinkedIn is off for this user. <Link className="underline" to={`/users/${p.name}/edit`}>Turn it on</Link> (Edit user, LinkedIn).
        </p>
      ) : (
        <>
          <dl className="grid grid-cols-3 gap-2 text-center text-sm">
            <div><dt className="text-xs text-slate-500">Applied today</dt><dd className="text-xl font-bold">{stats.applied_today}</dd></div>
            <div><dt className="text-xs text-slate-500">Total applied</dt><dd className="text-xl font-bold">{stats.applied_total}</dd></div>
            <div><dt className="text-xs text-slate-500">Queued</dt><dd className="text-xl font-bold">{stats.queued}</dd></div>
          </dl>
          {p.today && (
            <p className="text-xs text-slate-600 dark:text-slate-300" aria-label="Today">
              Today: <b>{p.today[site].applied}</b> applied · <b>{p.today[site].skipped}</b> skipped · <b>{p.today[site].failed}</b> failed · <b>{p.today[site].waiting}</b> waiting for you
              {p.today[site].early_access > 0 && <> · <b>{p.today[site].early_access}</b> early-access interests</>}
            </p>
          )}
          {stats.needs_input > 0 && (
            <p className="rounded bg-amber-50 p-2 text-xs text-amber-900" role="status">
              {stats.needs_input} job{stats.needs_input === 1 ? '' : 's'} waiting for your answer. <Link className="underline" to={`/questions?profile=${p.name}`}>Answer now</Link>
            </p>
          )}
          <p className="text-xs text-slate-600 dark:text-slate-300" aria-label="What the agent found">
            Found: <b>{stats.queued}</b> waiting to apply · <b>{stats.skipped}</b> skipped · <b>{stats.needs_review}</b> to finish by hand · <b>{stats.failed}</b> failed
          </p>
          <p className={`text-xs ${stats.last_run?.status === 'failed' ? 'text-red-700' : 'text-slate-500'}`} title={stats.last_run?.detail}>
            {stats.last_run ? `Last run: ${stats.last_run.kind} - ${stats.last_run.status}${stats.last_run.detail ? ` (${stats.last_run.detail.slice(0, 140)})` : ''}` : 'Never run yet'}
          </p>
        </>
      )}
      {noLogin && <p className="rounded bg-amber-50 p-2 text-xs text-amber-900" role="alert">{label} login missing. <Link className="underline" to={`/users/${p.name}/edit`}>Add it</Link> before running.</p>}
      <div className="mt-auto flex flex-wrap gap-2">
        {busy
          ? <button className="btn-danger" onClick={() => act(() => api.stopProfile(p.name, site), `Stopped ${label}`)}>Stop {label}</button>
          : <button className="btn-primary" disabled={liOff || noLogin} onClick={() => act(() => api.startRuns([p.name], site === 'linkedin' ? 'linkedin' : 'all'), `Started ${label}: applying for real`)}>Start {label}</button>}
        {p.paused
          ? <button className="btn-secondary" onClick={() => act(() => api.resume(p.name), 'Resumed')}>Resume schedule</button>
          : <button className="btn-secondary" onClick={() => act(() => api.pause(p.name), 'Paused (both sites)')}>Pause schedule</button>}
        {!liOff && <Link className="btn-secondary" to={`/results?profile=${p.name}&tab=applied&site=${site}`}>Applied jobs ({stats.applied_total})</Link>}
        {site === 'naukri' && <Link className="btn-secondary" to={`/users/${p.name}/visibility`}>Profile visibility</Link>}
        {site === 'linkedin' && <button className="btn-secondary" title="Sign in to Gmail once in the window that opens, so the agent can open company verification emails for you" onClick={() => act(() => api.connectGmail(p.name), 'A Gmail window is opening: sign in there')}>{p.gmail?.status === 'expired' ? 'Gmail session expired: reconnect' : p.gmail_connected ? 'Gmail connected \u2713 (reconnect)' : 'Connect Gmail'}</button>}
        <Link className="btn-secondary" to={`/users/${p.name}/edit`}>Edit</Link>
        {status === 'blocked' && <button className="btn-secondary" onClick={() => act(() => api.resetBreaker(p.name, site), 'Block timer reset')}>Reset block timer</button>}
      </div>
    </article>
  )
}

export default function Dashboard() {
  const nav = useNavigate()
  const { data: profiles, error, reload } = usePoll(api.profiles, 3000)
  const { data: checks } = usePoll(api.check, 30000)
  const { data: auto, reload: reloadAuto } = usePoll(api.auto, 4000)
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const site: Platform = params.get('site') === 'linkedin' ? 'linkedin' : 'naukri'
  const [bothSites, setBothSites] = useState(false)
  const [tab, setTab] = useState<BoardTab>('skipped')
  const [reason, setReason] = useState('')
  const pickReason = (t: BoardTab, code?: string) => { setTab(t); setReason(code ?? ''); document.getElementById('jobs-board')?.scrollIntoView?.({ behavior: 'smooth' }) }
  const connected = !error
  const bad = (checks ?? []).filter((c) => !c.ok)
  const all = profiles ?? []
  const running = (st: Platform) => all.filter((p) => ACTIVE.includes(statusOf(p, st)))
  const idleReady = all.filter((p) => ready(p, site) && !ACTIVE.includes(statusOf(p, site)))
  const idleBoth = all.filter((p) => naukriReady(p) && !ACTIVE.includes(p.status_naukri) && !ACTIVE.includes(p.status_linkedin))
  const bulk = async (fn: () => Promise<unknown>, ok: string) => { try { await fn(); toast('ok', ok); reload() } catch (e) { toast('err', (e as Error).message) } }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-bold">Dashboard</h1>
        <span className={`text-xs ${connected ? 'text-emerald-600' : 'text-amber-600'}`}>{connected ? '● live' : '○ reconnecting…'}</span>
        <div className="ml-auto flex gap-2">
          <button className="btn-secondary" onClick={() => nav('/run')} disabled={!profiles?.length}>Run several users…</button>
          <Link className="btn-primary" to="/users/new">+ Add user</Link>
        </div>
      </div>
      <NeedsYouPanel onGmail={(n) => bulk(() => api.connectGmail(n), 'A Gmail window is opening: sign in there')} />
      <ScheduleBanner auto={auto} onChange={reloadAuto} />
      <ClaudeUsage />
      <div role="tablist" aria-label="Site" className="flex flex-wrap items-center gap-2">
        {SITES.map((t) => (
          <button key={t.id} role="tab" aria-selected={site === t.id} className={site === t.id ? 'btn-primary' : 'btn-secondary'} onClick={() => setParams({ site: t.id })}>
            {t.label}{running(t.id).length > 0 ? ` (${running(t.id).length} running)` : ''}
          </button>
        ))}
        <span className="ml-auto flex flex-wrap gap-2">
          <button className="btn-danger" disabled={idleReady.length === 0} title="Every user who is idle on this site"
            onClick={() => bulk(() => api.startRuns(idleReady.map((p) => p.name), site === 'linkedin' ? 'linkedin' : 'all'), `Started ${idleReady.length} ${site === 'linkedin' ? 'LinkedIn' : 'Naukri'} run(s) in parallel`)}>
            Start all on {site === 'linkedin' ? 'LinkedIn' : 'Naukri'} ({idleReady.length})
          </button>
          <button className="btn-secondary" disabled={running(site).length === 0}
            onClick={() => bulk(() => Promise.all(running(site).map((p) => api.stopProfile(p.name, site))), `Stopped ${site === 'linkedin' ? 'LinkedIn' : 'Naukri'}`)}>
            Stop all on {site === 'linkedin' ? 'LinkedIn' : 'Naukri'}
          </button>
          <button className="btn-danger" disabled={idleBoth.length === 0} title="Naukri and LinkedIn run side by side, for every user at once"
            onClick={() => bulk(() => api.startRuns(idleBoth.map((p) => p.name), 'both'), `Started ${idleBoth.length} user(s) on both sites in parallel`)}>
            Run everyone on both sites ({idleBoth.length})
          </button>
        </span>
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
            <li>Open <b>Settings</b> once to choose the AI model and your time zone (optional).</li>
            <li>Click <b>Add user</b> and upload a CV (or type the details).</li>
            <li>Enter the Naukri email and password.</li>
            <li>Pick your CTC, notice period and locations.</li>
            <li>Press <b>Start applying</b>. It applies for real, and every application shows up under <b>Applied jobs</b>.</li>
          </ol>
          <Link className="btn-primary mt-4" to="/users/new">Add your first user</Link>
        </Empty>
      )}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{profiles?.map((p) => <Card key={`${p.name}-${site}`} p={p} site={site} onChange={reload} />)}</div>
      <SummaryPanel onPick={pickReason} />
      <div id="jobs-board"><JobsBoard profiles={all.map((p) => p.name)} tab={tab} reason={reason} onTab={pickReason} /></div>
      <ActivityFeed site={site} bothSites={bothSites} />
      <label className="flex items-center gap-1 text-xs"><input type="checkbox" checked={bothSites} onChange={(e) => setBothSites(e.target.checked)} /> Show both sites in the activity feed</label>
    </div>
  )
}
