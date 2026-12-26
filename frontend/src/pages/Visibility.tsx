import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import { useToast } from '../components/ui'

const HEADLINE_MAX = 250
const SUMMARY_MAX = 1000

export default function Visibility() {
  const { name = '' } = useParams()
  const toast = useToast()
  const [analysing, setAnalysing] = useState(false)
  const { data, reload } = usePoll(() => api.visibility(name), analysing ? 3000 : 60000)
  const plan = data?.plan ?? null
  const [headline, setHeadline] = useState('')
  const [summary, setSummary] = useState('')
  const [skills, setSkills] = useState<Set<string>>(new Set())
  const [kws, setKws] = useState<Set<string>>(new Set())
  const [startedAt, setStartedAt] = useState('')

  useEffect(() => {
    if (!plan) return
    setHeadline(plan.headline); setSummary(plan.summary)
    setSkills(new Set(plan.key_skills)); setKws(new Set(plan.search_keywords))
    if (analysing && plan.generated_at !== startedAt) { setAnalysing(false); toast('ok', 'Analysis finished') }
  }, [plan?.generated_at]) // eslint-disable-line react-hooks/exhaustive-deps

  const analyse = async () => {
    try {
      setStartedAt(plan?.generated_at ?? '')
      await api.startRuns([name], 'visibility')
      setAnalysing(true)
      toast('ok', 'Looking at live Naukri listings for your job titles. This takes a minute or two.')
      reload()
    } catch (e) { toast('err', (e as Error).message) }
  }
  const save = async () => {
    try {
      const r = await api.applyVisibility(name, { headline: headline.trim() || undefined, summary: summary.trim() || undefined, skills: [...skills], keywords: [...kws] })
      toast('ok', `Saved (${r.applied.join(', ')}). The next profile update writes it to your Naukri profile.`)
    } catch (e) { toast('err', (e as Error).message) }
  }
  const writeNow = async () => {
    if (!window.confirm('This edits your real Naukri profile (headline, summary, key skills). Continue?')) return
    try { await save(); await api.startRuns([name], 'update'); toast('ok', 'Updating your Naukri profile now') } catch (e) { toast('err', (e as Error).message) }
  }
  const toggle = (set: Set<string>, setter: (s: Set<string>) => void, v: string) => { const n = new Set(set); n.has(v) ? n.delete(v) : n.add(v); setter(n) }
  const tooLong = headline.length > HEADLINE_MAX || summary.length > SUMMARY_MAX
  const editable = useMemo(() => new Set(data?.can_edit_skills ?? []), [data])

  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <div className="flex items-center gap-3">
        <h1 className="text-2xl font-bold">Profile visibility: {name}</h1>
        <Link className="ml-auto text-sm underline" to="/">Back</Link>
      </div>
      <section className="card space-y-2">
        <p className="text-sm text-slate-600 dark:text-slate-300">
          Recruiters find candidates by the skills and titles in their job posts. This reads live Naukri listings for your job titles and cities,
          then shows how to present <strong>your real skills</strong> so you match what they search for. Skills you do not have are never added anywhere.
        </p>
        <button className="btn-primary" onClick={analyse} disabled={analysing}>{analysing ? 'Analysing…' : plan ? 'Analyse again' : 'Analyse the market'}</button>
        {plan && <p className="text-xs text-slate-500">Last analysis: {plan.generated_at.replace('T', ' ').replace('+00:00', ' UTC')} · {plan.market.jobs_scanned} listings · {plan.market.keywords.join(', ')}</p>}
      </section>

      {plan && (
        <>
          {plan.notes.map((n) => <p key={n} className="rounded bg-amber-50 p-2 text-sm text-amber-900" role="status">{n}</p>)}
          <section className="card space-y-2" aria-label="Coverage">
            <h2 className="font-semibold">Your skills cover {plan.coverage_pct}% of what recruiters ask for</h2>
            <div className="h-2 w-full rounded bg-slate-200 dark:bg-slate-700" role="progressbar" aria-valuenow={plan.coverage_pct} aria-valuemin={0} aria-valuemax={100}>
              <div className="h-2 rounded bg-indigo-600" style={{ width: `${plan.coverage_pct}%` }} />
            </div>
          </section>

          <section className="card space-y-2">
            <h2 className="font-semibold">Key skills to feature <span className="text-xs font-normal text-slate-500">(most requested first; yours only)</span></h2>
            <div className="flex flex-wrap gap-2">
              {plan.key_skills.filter((s) => editable.has(s)).map((s) => (
                <label key={s} className="flex items-center gap-1 rounded-full border border-slate-300 px-2 py-1 text-sm dark:border-slate-600">
                  <input type="checkbox" checked={skills.has(s)} onChange={() => toggle(skills, setSkills, s)} /> {s}
                  {plan.featured_skills.find((f) => f.skill === s) && <span className="text-xs text-indigo-600">{Math.round((plan.featured_skills.find((f) => f.skill === s)?.share ?? 0) * 100)}%</span>}
                </label>
              ))}
            </div>
          </section>

          {plan.gaps.length > 0 && (
            <section className="card space-y-2">
              <h2 className="font-semibold">In demand, but not on your CV</h2>
              <p className="help">Not added anywhere. If you really have one, add it to your skills first (Edit user), then analyse again.</p>
              <ul className="flex flex-wrap gap-2">{plan.gaps.map((g) => <li key={g.skill} className="rounded-full bg-slate-100 px-2 py-1 text-sm dark:bg-slate-700">{g.skill} <span className="text-xs text-slate-500">{Math.round(g.share * 100)}%</span></li>)}</ul>
            </section>
          )}

          <section className="card space-y-3">
            <div>
              <label className="label" htmlFor="hl">Headline <span className="text-xs text-slate-500">{headline.length}/{HEADLINE_MAX}</span></label>
              <textarea id="hl" className="input min-h-16" value={headline} onChange={(e) => setHeadline(e.target.value)} aria-invalid={headline.length > HEADLINE_MAX} />
            </div>
            <div>
              <label className="label" htmlFor="sm">Profile summary <span className="text-xs text-slate-500">{summary.length}/{SUMMARY_MAX}</span></label>
              <textarea id="sm" className="input min-h-32" value={summary} onChange={(e) => setSummary(e.target.value)} aria-invalid={summary.length > SUMMARY_MAX} />
              <p className="help">Built only from your CV facts{plan.llm_polished ? ' and polished by the AI (checked: nothing added)' : ''}. Edit freely, but keep it true.</p>
            </div>
          </section>

          {plan.search_keywords.length > 0 && (
            <section className="card space-y-2">
              <h2 className="font-semibold">More job titles to search for <span className="text-xs font-normal text-slate-500">(common titles in your field)</span></h2>
              <div className="flex flex-wrap gap-2">{plan.search_keywords.map((k) => (
                <label key={k} className="flex items-center gap-1 rounded-full border border-slate-300 px-2 py-1 text-sm dark:border-slate-600"><input type="checkbox" checked={kws.has(k)} onChange={() => toggle(kws, setKws, k)} /> {k}</label>
              ))}</div>
            </section>
          )}

          <div className="flex flex-wrap gap-2">
            <button className="btn-primary" disabled={tooLong} onClick={save}>Save</button>
            <button className="btn-danger" disabled={tooLong} onClick={writeNow}>Save and write to Naukri now</button>
          </div>
        </>
      )}
    </div>
  )
}
