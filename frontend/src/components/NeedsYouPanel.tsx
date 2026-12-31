import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'
import type { AttentionItem } from '../lib/types'

const ICON: Record<AttentionItem['kind'], string> = { question: '💬', captcha: '🧩', gmail: '✉️', profile_fact: '📝', login: '🔑', company_site: '🏢', ai: '🤖' }
const TONE: Record<AttentionItem['level'], string> = { error: 'border-red-300 bg-red-50 text-red-900', warn: 'border-amber-300 bg-amber-50 text-amber-900', info: 'border-slate-300 bg-slate-50 text-slate-800' }

/** One list of everything that is waiting for the user, with the exact action for each. Green when there is nothing. */
export default function NeedsYouPanel({ onGmail }: { onGmail?: (profile: string) => void }) {
  const { data, error } = usePoll(() => api.attention(), 4000)
  if (error && !data) return <p className="card text-sm text-amber-800" role="alert">Cannot load what needs you: {error}</p>
  if (!data) return null
  if (data.count === 0) return <p className="rounded border border-emerald-300 bg-emerald-50 p-3 text-sm text-emerald-900" role="status"><span aria-hidden>✓ </span>Nothing needs you right now.</p>
  const worst: AttentionItem['level'] = data.items.some((i) => i.level === 'error') ? 'error' : data.items.some((i) => i.level === 'warn') ? 'warn' : 'info'
  return (
    <section className={`rounded border p-3 ${TONE[worst]}`} aria-label="Needs you">
      <h2 className="mb-2 font-semibold"><span aria-hidden>{worst === 'error' ? '⛔ ' : '⚠ '}</span>{data.count} thing{data.count === 1 ? '' : 's'} need{data.count === 1 ? 's' : ''} you</h2>
      <ul className="space-y-1.5 text-sm">
        {data.items.slice(0, 8).map((i, k) => (
          <li key={`${i.kind}-${i.profile}-${i.job}-${k}`} className="flex flex-wrap items-center gap-2">
            <span aria-hidden>{ICON[i.kind]}</span>
            <span className="min-w-0 flex-1"><b>{i.display_name ? `${i.display_name}: ` : ''}{i.title}</b> <span className="opacity-80">{i.text}</span></span>
            {i.link.startsWith('/?connect_gmail=') && onGmail
              ? <button className="btn-secondary" onClick={() => onGmail(i.profile)}>{i.action}</button>
              : i.link ? <Link className="btn-secondary" to={i.link}>{i.action}</Link> : <span className="text-xs font-semibold">{i.action}</span>}
          </li>
        ))}
      </ul>
      {data.items.length > 8 && <p className="mt-1 text-xs">and {data.items.length - 8} more.</p>}
    </section>
  )
}
