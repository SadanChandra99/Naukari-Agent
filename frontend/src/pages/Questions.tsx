import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import { Empty, useToast } from '../components/ui'
import type { PendingQuestion } from '../lib/types'

function Answer({ q, onDone }: { q: PendingQuestion; onDone: () => void }) {
  const toast = useToast()
  const [value, setValue] = useState('')
  const [always, setAlways] = useState(false)
  const [busy, setBusy] = useState(false)
  const id = `q${q.id}`
  const submit = async () => {
    setBusy(true)
    try {
      const r = await api.answerQuestion(q.id, value.trim(), always ? 'always' : 'job')
      toast('ok', r.requeued ? 'Thanks. The job is back in the queue and will be applied on the next run.' : 'Thanks. The job still has other questions waiting.')
      onDone()
    } catch (e) { toast('err', (e as Error).message) } finally { setBusy(false) }
  }
  const skip = async () => {
    setBusy(true)
    try { await api.skipQuestion(q.id); toast('ok', 'Skipped. This job will not be applied to.'); onDone() } catch (e) { toast('err', (e as Error).message) } finally { setBusy(false) }
  }
  return (
    <li className="card space-y-2" aria-label={`Question for ${q.job_title}`}>
      <p className="text-sm text-slate-500">
        <b>{q.profile}</b> · {q.platform === 'linkedin' ? 'LinkedIn' : 'Naukri'} ·{' '}
        {/^https?:\/\//.test(q.url) ? <a className="text-indigo-600 underline" href={q.url} target="_blank" rel="noreferrer noopener">{q.job_title}</a> : q.job_title} at {q.company}
      </p>
      <label className="label" htmlFor={id}>{q.question}</label>
      {q.options.length > 0 ? (
        <select id={id} className="input" value={value} onChange={(e) => setValue(e.target.value)}>
          <option value="">Choose…</option>{q.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      ) : q.input_type === 'textarea'
        ? <textarea id={id} className="input min-h-24" value={value} onChange={(e) => setValue(e.target.value)} />
        : <input id={id} className="input" type={q.input_type === 'number' ? 'number' : 'text'} value={value} onChange={(e) => setValue(e.target.value)} />}
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={always} onChange={(e) => setAlways(e.target.checked)} /> Always answer this exact question this way (saved to the profile)</label>
      <div className="flex gap-2">
        <button className="btn-primary" disabled={!value.trim() || busy} onClick={submit}>Save answer</button>
        <button className="btn-secondary" disabled={busy} onClick={skip}>Skip this job</button>
      </div>
    </li>
  )
}

export default function Questions() {
  const [params] = useSearchParams()
  const profile = params.get('profile') ?? undefined
  const { data, reload } = usePoll(() => api.questions(profile), 5000)
  const rows = data?.questions ?? []
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <div className="flex items-center gap-3">
        <h1 className="text-2xl font-bold">Needs your input{profile ? `: ${profile}` : ''}</h1>
        <Link className="ml-auto text-sm underline" to="/">Back</Link>
      </div>
      <p className="text-sm text-slate-600 dark:text-slate-300">
        The agent never guesses salary, legal, personal or technical facts. When an application asks something your profile does not answer, the job waits here.
        Answer once and the job is applied on the next run.
      </p>
      {rows.length === 0
        ? <Empty title="Nothing needs your input">Questions appear here when a form asks something your profile cannot answer.</Empty>
        : <ul className="space-y-3">{rows.map((q) => <Answer key={q.id} q={q} onDone={reload} />)}</ul>}
    </div>
  )
}
