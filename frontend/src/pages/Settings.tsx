import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import { Toggle, useToast } from '../components/ui'
import type { MachineSettings } from '../lib/types'

const PROVIDERS: Record<string, string> = {
  ollama: 'Ollama (free, runs on this computer)', groq: 'Groq (free tier, needs a key)', gemini: 'Google Gemini (needs a key)',
  openai_compat: 'OpenAI-compatible server (LM Studio, OpenRouter...)', none: 'No AI (rules only)',
}
const KEYS: Record<string, { secret: string; label: string; model: string }> = {
  groq: { secret: 'GROQ_API_KEY', label: 'Groq API key', model: 'llm.groq.model' },
  gemini: { secret: 'GEMINI_API_KEY', label: 'Gemini API key', model: 'llm.gemini.model' },
  openai_compat: { secret: 'OPENAI_COMPAT_API_KEY', label: 'API key (if the server needs one)', model: 'llm.openai_compat.model' },
}

export default function Settings() {
  const toast = useToast()
  const [s, setS] = useState<MachineSettings | null>(null)
  const [vals, setVals] = useState<Record<string, string | boolean | string[]>>({})
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const load = useCallback(() => api.settings().then((r) => { setS(r); setVals(r.values) }).catch((e) => toast('err', e.message)), [toast])
  useEffect(() => { void load() }, [load])
  if (!s) return <p className="p-4">Loading…</p>

  const provider = String(vals['llm.provider'])
  const set = (k: string, v: string | boolean | string[]) => setVals((p) => ({ ...p, [k]: v }))
  const text = (k: string) => String(vals[k] ?? '')
  const keyInfo = KEYS[provider]

  const save = async () => {
    setBusy(true)
    try {
      const changed = Object.fromEntries(Object.entries(vals).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(s.values[k])))
      const r = await api.saveSettings(changed, keyInfo && key ? { [keyInfo.secret]: key } : {})
      setS(r); setVals(r.values); setKey('')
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
        <p className="text-xs">Used to answer screening questions and judge borderline jobs. The agent still works without it, using each user's profile and rules.</p>
        <label className="block text-sm">Provider
          <select className="input mt-1 w-full" value={provider} onChange={(e) => set('llm.provider', e.target.value)}>
            {Object.entries(PROVIDERS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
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
