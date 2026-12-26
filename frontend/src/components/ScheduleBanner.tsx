import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { humanInterval } from '../lib/validate'
import { useToast } from './ui'
import type { AutoStatus } from '../lib/types'

const countdown = (at?: number, now = Date.now()): string => {
  if (!at) return ''
  const s = Math.max(0, Math.round(at - now / 1000))
  return s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min` : s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`
}

/** Shown while a repeat schedule is on: who, how often, when the next round starts, and a Stop button. */
export default function ScheduleBanner({ auto, onChange }: { auto?: AutoStatus; onChange: () => void }) {
  const toast = useToast()
  const [, tick] = useState(0)
  useEffect(() => { const t = setInterval(() => tick((x) => x + 1), 1000); return () => clearInterval(t) }, [])
  if (!auto?.active) return null
  const stop = async () => { try { await api.stopAuto(); toast('ok', 'Repeat schedule stopped'); onChange() } catch (e) { toast('err', (e as Error).message) } }
  return (
    <section className="card flex flex-wrap items-center gap-3 border-indigo-300 bg-indigo-50 dark:bg-indigo-950" aria-label="Repeat schedule is on">
      <div className="min-w-0 flex-1 text-sm">
        <b>Repeat schedule ON</b> - applying for real for <b>{auto.profiles?.join(', ')}</b> every{' '}
        <b>{humanInterval(auto.interval_minutes ?? 0)}</b> ({auto.kind === 'all' ? 'Naukri: update profile + search + apply' : auto.kind === 'linkedin' ? 'LinkedIn: search + apply' : auto.kind === 'both' ? 'Naukri (profile refreshed every 30 min) + LinkedIn: search + apply' : 'Naukri: refresh profile (every 30 min) + search + apply'}).
        <span className="ml-2 text-slate-600 dark:text-slate-300">Round {auto.rounds}, next in {countdown(auto.next_run_at)}.</span>
      </div>
      <button className="btn-danger" onClick={stop}>Stop schedule</button>
    </section>
  )
}
