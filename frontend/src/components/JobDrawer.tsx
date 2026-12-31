import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useToast } from './ui'
import ReasonChip from './ReasonChip'
import type { JobTimeline } from '../lib/types'

/** Side panel for one job: its own timeline (found, evaluated, decided, each attempt), the exact reason, and what the user can do next. */
export default function JobDrawer({ id, onClose, onChanged }: { id: number; onClose: () => void; onChanged: () => void }) {
  const [data, setData] = useState<JobTimeline>()
  const [error, setError] = useState('')
  const toast = useToast()
  const close = useRef<HTMLButtonElement>(null)
  useEffect(() => { api.jobTimeline(id).then(setData).catch((e: Error) => setError(e.message)); close.current?.focus() }, [id])
  useEffect(() => { const h = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }; window.addEventListener('keydown', h); return () => window.removeEventListener('keydown', h) }, [onClose])
  const act = async (fn: () => Promise<unknown>, ok: string) => { try { await fn(); toast('ok', ok); onChanged(); onClose() } catch (e) { toast('err', (e as Error).message) } }
  const j = data?.job
  return (
    <aside role="dialog" aria-modal="true" aria-label="Job details" className="fixed inset-y-0 right-0 z-40 w-full max-w-md overflow-y-auto border-l border-slate-200 bg-white p-4 shadow-2xl dark:border-slate-700 dark:bg-slate-800">
      <div className="flex items-start gap-2">
        <h2 className="min-w-0 flex-1 font-semibold">{j ? `${j.title || 'Job'} at ${j.company || '?'}` : 'Job'}</h2>
        <button ref={close} className="btn-secondary" onClick={onClose} aria-label="Close details">Close</button>
      </div>
      {error && <p className="mt-2 text-sm text-red-700" role="alert">{error}</p>}
      {!data && !error && <p className="mt-2 text-sm text-slate-500">Loading…</p>}
      {j && data && (
        <div className="mt-3 space-y-3 text-sm">
          <p className="flex flex-wrap items-center gap-2"><ReasonChip code={j.reason_code} label={j.reason_label} /><span className="text-xs text-slate-500">{j.status} · {j.platform} · {j.location}{j.score != null ? ` · score ${j.score}` : ''}</span></p>
          <p>{j.reason || 'No reason was recorded.'}</p>
          {j.detail && <p className="rounded bg-slate-50 p-2 text-xs dark:bg-slate-700">{j.detail}</p>}
          {data.questions.length > 0 && (
            <div><h3 className="font-semibold">Questions</h3><ul className="list-disc pl-5">{data.questions.map((q) => <li key={q.id}>{q.question} <i className="text-slate-500">({q.status})</i></li>)}</ul></div>
          )}
          <div><h3 className="font-semibold">What you can do</h3><ul className="list-disc pl-5">{data.next.map((n) => <li key={n}>{n}</li>)}</ul></div>
          <div className="flex flex-wrap gap-2">
            {/^https?:\/\//.test(j.url) && <a className="btn-secondary" href={j.url} target="_blank" rel="noreferrer noopener">Open job</a>}
            {data.questions.some((q) => q.status === 'open') && <Link className="btn-primary" to={`/questions?profile=${j.profile}`}>Answer question</Link>}
            {j.status !== 'applied' && j.status !== 'queued' && <button className="btn-primary" onClick={() => act(() => api.retryJob(j.id), 'Back in the queue')}>Retry</button>}
            {j.status !== 'applied' && <button className="btn-secondary" onClick={() => act(() => api.ignoreJob(j.id), 'Ignored')}>Ignore</button>}
          </div>
          <div>
            <h3 className="font-semibold">Timeline</h3>
            {data.timeline.length === 0 ? <p className="text-xs text-slate-500">No steps were recorded for this job.</p> : (
              <ol className="mt-1 space-y-1 border-l-2 border-slate-200 pl-3 text-xs dark:border-slate-600">
                {data.timeline.map((t) => <li key={t.id}><time className="text-slate-500">{new Date(t.ts * 1000).toLocaleString()}</time> {t.message}{t.reason_label && <i className="ml-1 text-slate-500">({t.reason_label})</i>}</li>)}
              </ol>
            )}
          </div>
        </div>
      )}
    </aside>
  )
}
