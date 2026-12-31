import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import type { BoardTab, ReasonCount } from '../lib/types'

type Range = 'today' | '7d' | '30d'
const RANGES: { id: Range; label: string }[] = [{ id: 'today', label: 'Today' }, { id: '7d', label: '7 days' }, { id: '30d', label: '30 days' }]

function Bars({ title, rows, tab, onPick }: { title: string; rows: ReasonCount[]; tab: BoardTab; onPick: (tab: BoardTab, code: string) => void }) {
  const total = rows.reduce((a, r) => a + r.n, 0)
  if (!rows.length) return <div><h3 className="text-sm font-semibold">{title}</h3><p className="text-xs text-slate-500">Nothing in this range.</p></div>
  const max = Math.max(...rows.map((r) => r.n))
  return (
    <div>
      <h3 className="text-sm font-semibold">{title} <span className="font-normal text-slate-500">({total})</span></h3>
      <ul className="mt-1 space-y-1">
        {rows.map((r) => (
          <li key={r.code}>
            <button className="flex w-full items-center gap-2 text-left text-xs hover:underline" onClick={() => onPick(tab, r.code)} title={`Show these jobs`}>
              <span className="w-32 shrink-0 truncate">{r.label}</span>
              <span className="h-2 flex-1 rounded bg-slate-100 dark:bg-slate-700" aria-hidden><span className="block h-2 rounded bg-indigo-500" style={{ width: `${Math.max(6, (100 * r.n) / max)}%` }} /></span>
              <b className="w-8 text-right">{r.n}</b>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** Totals and the "why": top skip and failure reasons (click one to filter the jobs board), plus applied per day. */
export default function SummaryPanel({ profile, onPick }: { profile?: string; onPick: (tab: BoardTab, code: string) => void }) {
  const [range, setRange] = useState<Range>('7d')
  const { data, error, reload } = usePoll(() => api.summary(range, profile), 8000)
  useEffect(() => { reload() }, [reload, range, profile])
  if (error && !data) return <section className="card text-sm text-amber-800" role="alert">Cannot load the summary: {error}</section>
  if (!data) return <section className="card text-sm text-slate-500">Loading the summary…</section>
  const c = data.counts
  const skipTotal = data.skip_reasons.reduce((a, r) => a + r.n, 0)
  const top = data.skip_reasons.slice(0, 3).map((r) => `${r.n} ${r.label.toLowerCase()}`).join(', ')
  const maxDay = Math.max(1, ...data.applied_per_day.map((d) => d.n))
  return (
    <section className="card space-y-3" aria-label="Why summary">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-semibold">Why jobs were skipped or failed</h2>
        <div role="group" aria-label="Range" className="ml-auto flex gap-1">
          {RANGES.map((r) => <button key={r.id} aria-pressed={range === r.id} className={range === r.id ? 'btn-primary' : 'btn-secondary'} onClick={() => setRange(r.id)}>{r.label}</button>)}
        </div>
      </div>
      <p className="text-sm" aria-label="Totals">
        <b>{c.applied}</b> applied · <b>{c.skipped}</b> skipped · <b>{c.failed}</b> failed · <b>{c.waiting}</b> waiting for you · <b>{c.company_site}</b> company-site · <b>{data.early_access_shared}</b> early-access interests shared
      </p>
      {skipTotal > 0 && <p className="text-xs text-slate-600 dark:text-slate-300">{skipTotal} skipped: {top}{data.skip_reasons.length > 3 ? ', and others' : ''}.</p>}
      <div className="grid gap-4 sm:grid-cols-2">
        <Bars title="Skipped because" rows={data.skip_reasons} tab="skipped" onPick={onPick} />
        <Bars title="Failed because" rows={data.failure_reasons} tab="failed" onPick={onPick} />
        {data.review_reasons.length > 0 && <Bars title="Waiting for you because" rows={data.review_reasons} tab="waiting" onPick={onPick} />}
        <div>
          <h3 className="text-sm font-semibold">Applied per day</h3>
          <ol className="mt-1 flex h-16 items-end gap-1" aria-label="Applied per day">
            {data.applied_per_day.map((d) => (
              <li key={d.day} className="flex flex-1 flex-col items-center justify-end text-[10px]" title={`${d.day}: ${d.n} applied`}>
                <span>{d.n}</span><span className="w-full rounded-t bg-emerald-500" style={{ height: `${Math.max(2, (100 * d.n) / maxDay) * 0.4}px` }} aria-hidden />
                <span className="text-slate-500">{d.day.slice(5)}</span>
              </li>
            ))}
          </ol>
        </div>
      </div>
    </section>
  )
}
