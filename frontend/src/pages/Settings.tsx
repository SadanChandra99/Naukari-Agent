import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import { Toggle, useToast } from '../components/ui'
import type { MachineSettings } from '../lib/types'

const PROVIDERS: Record<string, string> = {
  ollama: 'Ollama (free, runs on this computer)', groq: 'Groq (free tier, needs a key)', gemini: 'Google Gemini (needs a key)',
  openai: 'OpenAI (needs an API key)', anthropic: 'Anthropic API (needs an API key)',
  openai_compat: 'OpenAI-compatible server (LM Studio, OpenRouter...)',
  claude_cli: 'Claude (uses your own Claude CLI, no API key)', none: 'No AI (rules only)',
}
const KEYS: Record<string, { secret: string; label: string; model: string }> = {
  groq: { secret: 'GROQ_API_KEY', label: 'Groq API key', model: 'llm.groq.model' },
  gemini: { secret: 'GEMINI_API_KEY', label: 'Gemini API key', model: 'llm.gemini.model' },
  openai: { secret: 'OPENAI_API_KEY', label: 'OpenAI API key', model: 'llm.openai.model' },
  anthropic: { secret: 'ANTHROPIC_API_KEY', label: 'Anthropic API key', model: 'llm.anthropic.model' },
  openai_compat: { secret: 'OPENAI_COMPAT_API_KEY', label: 'API key (if the server needs one)', model: 'llm.openai_compat.model' },
}

type SetFn = (k: string, v: string | boolean | number | string[]) => void

function ClaudeFields({ s, text, set, bridgeToken, setBridgeToken }: { s: MachineSettings; text: (k: string) => string; set: SetFn; bridgeToken: string; setBridgeToken: (v: string) => void }) {
  const c = s.claude_cli
  const num = (k: string) => text(k)
  return (<>
    <p className="rounded bg-slate-50 p-2 text-xs dark:bg-slate-700" role="status">
      {c?.mode === 'local' && <>Found the Claude CLI at <code>{c.path}</code>. </>}
      {c?.mode === 'bridge' && <>Using the bridge on your computer. </>}
      {c?.mode === 'missing' && <b className="text-red-700">The Claude CLI was not found. Install Claude Code and run <code>claude</code> once to sign in, or (Docker/Podman) start <code>python scripts/claude_bridge.py</code> on your computer and fill the bridge fields below. </b>}
      Claude calls today: <b>{c?.used_today ?? 0}</b>{c && c.daily_limit > 0 ? <> / <b>{c.daily_limit}</b></> : ' (no daily limit)'}.
      {c && c.daily_limit > 0 && c.agent_limit != null && <> The company-site AI agent has used <b>{c.agent_used_today ?? 0}</b> of its <b>{c.agent_limit}</b>.</>}
      {c?.resets_at && <> The count starts again at {new Date(c.resets_at).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })}.</>}
    </p>
    <label className="block text-sm">Daily limit (Claude calls per day, 0 = no limit)
      <input className="input mt-1 w-full" type="number" min={0} value={num('llm.claude_cli.daily_limit')} onChange={(e) => set('llm.claude_cli.daily_limit', e.target.value)} />
    </label>
    <p className="text-xs">When the limit is reached the agent stops calling Claude for the rest of the day (it falls back to the next AI, or to rules) and continues tomorrow. Each screening question or borderline job is one call; they use your own Claude plan.</p>
    <label className="block text-sm">Model (empty = the CLI's default)
      <input className="input mt-1 w-full" value={text('llm.claude_cli.model')} onChange={(e) => set('llm.claude_cli.model', e.target.value)} />
    </label>
    <label className="block text-sm">Share of the limit for the company-site AI agent (%)
      <input className="input mt-1 w-full" type="number" min={0} max={100} value={num('llm.claude_cli.agent_share')} onChange={(e) => set('llm.claude_cli.agent_share', e.target.value)} />
    </label>
    <p className="text-xs">The rest is always kept for job matching and screening answers, so the agent can never use up the whole day's allowance. 100 = no separate share.</p>
    <label className="block text-sm">Simultaneous Claude calls
      <input className="input mt-1 w-full" type="number" min={1} max={8} value={num('llm.claude_cli.max_parallel')} onChange={(e) => set('llm.claude_cli.max_parallel', e.target.value)} />
    </label>
    <label className="block text-sm">Command (when running directly on this computer)
      <input className="input mt-1 w-full" value={text('llm.claude_cli.command')} onChange={(e) => set('llm.claude_cli.command', e.target.value)} />
    </label>
    <label className="block text-sm">Bridge address (only inside Docker/Podman, e.g. http://host.docker.internal:9324)
      <input className="input mt-1 w-full" value={text('llm.claude_cli.bridge_url')} onChange={(e) => set('llm.claude_cli.bridge_url', e.target.value)} />
    </label>
    <label className="block text-sm">Bridge token {s.secrets.CLAUDE_BRIDGE_TOKEN && <span className="text-green-700">(saved)</span>}
      <input className="input mt-1 w-full" type="password" autoComplete="off" placeholder={s.secrets.CLAUDE_BRIDGE_TOKEN ? 'leave empty to keep the saved token' : 'printed by claude_bridge.py'} value={bridgeToken} onChange={(e) => setBridgeToken(e.target.value)} />
    </label>
    <p className="text-xs text-amber-700">Privacy: the prompts contain CV and job text. They are sent to Anthropic through your own Claude account, like any hosted AI. The call has every tool switched off.</p>
  </>)
}

export default function Settings() {
  const toast = useToast()
  const [s, setS] = useState<MachineSettings | null>(null)
  const [vals, setVals] = useState<Record<string, string | boolean | number | string[]>>({})
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [bridgeToken, setBridgeToken] = useState('')
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null)
  const load = useCallback(() => api.settings().then((r) => { setS(r); setVals(r.values) }).catch((e) => toast('err', e.message)), [toast])
  useEffect(() => { void load() }, [load])
  if (!s) return <p className="p-4">Loading…</p>

  const provider = String(vals['llm.provider'])
  const set = (k: string, v: string | boolean | number | string[]) => setVals((p) => ({ ...p, [k]: v }))
  const text = (k: string) => String(vals[k] ?? '')
  const keyInfo = KEYS[provider]

  const save = async () => {
    setBusy(true)
    try {
      const whole = (v: unknown, lo: number, hi: number) => Math.min(hi, Math.max(lo, Math.floor(Number(v) || 0)))
      const clean: Record<string, string | boolean | number | string[]> = { ...vals }  // number boxes hold text while typing; send whole numbers
      if ('llm.claude_cli.daily_limit' in clean) clean['llm.claude_cli.daily_limit'] = whole(clean['llm.claude_cli.daily_limit'], 0, 100000)
      if ('llm.claude_cli.agent_share' in clean) clean['llm.claude_cli.agent_share'] = whole(clean['llm.claude_cli.agent_share'], 0, 100)
      if ('llm.claude_cli.max_parallel' in clean) clean['llm.claude_cli.max_parallel'] = whole(clean['llm.claude_cli.max_parallel'], 1, 8)
      const changed = Object.fromEntries(Object.entries(clean).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(s.values[k])))
      const secrets: Record<string, string> = { ...(keyInfo && key ? { [keyInfo.secret]: key } : {}), ...(bridgeToken ? { CLAUDE_BRIDGE_TOKEN: bridgeToken } : {}) }
      const r = await api.saveSettings(changed, secrets)
      setS(r); setVals(r.values); setKey(''); setBridgeToken('')
      toast('ok', r.restart_needed ? 'Saved. Restart the backend for the time zone to apply.' : 'Saved and applied.')
    } catch (e) { toast('err', (e as Error).message) } finally { setBusy(false) }
  }

  return (
    <div className="mx-auto max-w-2xl space-y-4">
      <h1 className="text-xl font-bold">Settings</h1>
      <p className="text-sm text-slate-600 dark:text-slate-300">
        These apply to this computer only. Everything about a person (CV, preferences, Naukri and LinkedIn logins) is set per user
        under <b>Add user</b> / <b>Edit</b>.
      </p>

      <section className="card space-y-3" aria-label="AI model">
        <h2 className="font-semibold">AI model</h2>
        <p className="text-xs">Used to answer screening questions, judge borderline jobs and drive the company-site AI agent. The agent still works without it, using each user's profile and rules. With "No AI", or when the AI is not reachable or its daily limit is used, company sites are filled by the built-in rules only.</p>
        <label className="block text-sm">Provider
          <select className="input mt-1 w-full" value={provider} onChange={(e) => set('llm.provider', e.target.value)}>
            {Object.entries(PROVIDERS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        {!['ollama', 'none', 'claude_cli', 'openai_compat'].includes(provider) && (
          <p className="text-xs text-amber-700">Privacy: CV and job text are sent to this hosted AI to answer questions. Ollama keeps everything on this computer.</p>
        )}
        {provider === 'ollama' && (<>
          <label className="block text-sm">Ollama address
            <input className="input mt-1 w-full" value={text('llm.ollama.base_url')} onChange={(e) => set('llm.ollama.base_url', e.target.value)} />
          </label>
          <label className="block text-sm">Model
            <input className="input mt-1 w-full" value={text('llm.ollama.model')} onChange={(e) => set('llm.ollama.model', e.target.value)} />
          </label>
          <p className="text-xs">In Docker the host's Ollama is found automatically. If you installed another model, the agent uses it instead of downloading this one.</p>
        </>)}
        {provider === 'openai_compat' && (
          <label className="block text-sm">Server address
            <input className="input mt-1 w-full" value={text('llm.openai_compat.base_url')} onChange={(e) => set('llm.openai_compat.base_url', e.target.value)} />
          </label>
        )}
        {provider === 'claude_cli' && <ClaudeFields s={s} text={text} set={set} bridgeToken={bridgeToken} setBridgeToken={setBridgeToken} />}
        {provider !== 'none' && (
          <div className="flex flex-wrap items-center gap-2">
            <button className="btn-secondary text-xs" onClick={async () => {
              setTest(null)
              try { const r = await api.testLlm(); setTest({ ok: r.ok, text: r.ok ? `Works: the AI replied "${r.reply}"${r.claude_cli && r.claude_cli.daily_limit > 0 ? `. Claude calls today: ${r.claude_cli.used_today} / ${r.claude_cli.daily_limit}` : ''}` : `Did not work: ${r.error}` }) } catch (e) { setTest({ ok: false, text: (e as Error).message }) }
            }}>Test the saved AI settings</button>
            {test && <span className={`text-xs ${test.ok ? 'text-green-700' : 'text-red-700'}`} role="status">{test.text}</span>}
          </div>
        )}
        {keyInfo && (<>
          <label className="block text-sm">Model name
            <input className="input mt-1 w-full" value={text(keyInfo.model)} onChange={(e) => set(keyInfo.model, e.target.value)} />
          </label>
          <label className="block text-sm">{keyInfo.label} {s.secrets[keyInfo.secret] && <span className="text-green-700">(saved)</span>}
            <input className="input mt-1 w-full" type="password" autoComplete="off" placeholder={s.secrets[keyInfo.secret] ? 'leave empty to keep the saved key' : 'paste the key'}
                   value={key} onChange={(e) => setKey(e.target.value)} />
          </label>
          {s.secrets[keyInfo.secret] && (
            <button className="btn-secondary text-xs" onClick={() => api.deleteSecret(keyInfo.secret).then(load).then(() => toast('ok', 'Key removed')).catch((e) => toast('err', e.message))}>Remove the saved key</button>
          )}
        </>)}
      </section>

      <section className="card space-y-3" aria-label="Browser and time">
        <h2 className="font-semibold">Browser and time</h2>
        <Toggle checked={!vals['browser.headless']} onChange={(v) => set('browser.headless', !v)} label="Show the browser window while it works (needed for CAPTCHAs, Teach mode and Connect Gmail)" />
        {s.headless_locked && <p className="text-xs text-amber-700">This server has no screen, so the browser always runs hidden.</p>}
        <label className="block text-sm">Time zone
          <div className="mt-1 flex gap-2">
            <input className="input w-full" value={text('schedule.timezone')} onChange={(e) => set('schedule.timezone', e.target.value)} />
            <button className="btn-secondary whitespace-nowrap" onClick={() => set('schedule.timezone', Intl.DateTimeFormat().resolvedOptions().timeZone)}>Use my browser's</button>
          </div>
          <span className="text-xs">Detected on this computer: {s.detected_timezone}. Example: Europe/London, America/New_York, Asia/Kolkata.</span>
        </label>
      </section>

      <button className="btn-primary" disabled={busy} onClick={save}>{busy ? 'Saving…' : 'Save settings'}</button>
    </div>
  )
}
