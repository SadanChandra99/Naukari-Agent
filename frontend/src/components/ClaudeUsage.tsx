import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { usePoll } from '../lib/usePoll'

/** "Claude calls today: 143 / 250" on the Dashboard, only when Claude is the AI in use (main or fallback). */
export default function ClaudeUsage() {
  const { data } = usePoll(api.settings, 30000)
  const c = data?.claude_cli
  const chain = (data?.values['llm.fallback_chain'] as string[] | undefined) ?? []
  if (!data || !c || (data.values['llm.provider'] !== 'claude_cli' && !chain.includes('claude_cli'))) return null
  const limited = c.daily_limit > 0
  const pct = limited ? Math.round((100 * c.used_today) / c.daily_limit) : 0
  const tone = !limited ? 'bg-slate-50 dark:bg-slate-700' : pct >= 100 ? 'bg-red-50 text-red-800' : pct >= 80 ? 'bg-amber-50 text-amber-900' : 'bg-slate-50 dark:bg-slate-700'
  const reset = c.resets_at ? new Date(c.resets_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''
  return (
    <p className={`rounded p-2 text-xs ${tone}`} role="status" aria-label="Claude usage today">
      Claude calls today: <b>{c.used_today}</b>{limited ? <> / <b>{c.daily_limit}</b></> : ' (no daily limit)'}
      {limited && pct >= 100 && <> — the limit is used: the agent now uses the next AI, or the built-in rules{reset ? `, until ${reset}` : ''}.</>}
      {limited && pct < 100 && reset && <> (starts again at {reset})</>}
      {' '}<Link className="underline" to="/settings">Change the limit</Link>
    </p>
  )
}
