import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import { useToast } from './ui'
import type { AccountsInfo, GmailInfo } from '../lib/types'

const PLAIN: { key: string; label: string; help: string; type?: string }[] = [
  { key: 'SITE_ACCOUNT_EMAIL', label: 'Email for company-site accounts', help: 'Used when a company site makes you create an account. Empty = the email in the profile.', type: 'email' },
  { key: 'SITE_ACCOUNT_USERNAME', label: 'User name (only if a sign-up form asks)', help: 'Optional.' },
  { key: 'SITE_ACCOUNT_PHONE', label: 'Phone for account forms (only if different)', help: 'Optional.' },
]
const GMAIL_TEXT: Record<string, string> = {
  connected: 'Connected', not_connected: 'Not connected', expired: 'Session expired: connect again',
}

/** Per-user company-site account details and the mailbox the agent reads verification links / codes from. Saved in the user's private .env. */
export default function CompanySites({ name }: { name: string }) {
  const toast = useToast()
  const [info, setInfo] = useState<AccountsInfo | null>(null)
  const [gmail, setGmail] = useState<GmailInfo | null>(null)
  const [vals, setVals] = useState<Record<string, string>>({})
  const [pw, setPw] = useState('')
  const [appPw, setAppPw] = useState('')
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null)
  const load = useCallback(() => {
    api.accounts(name).then((a) => { setInfo(a); setVals(a.values) }).catch((e) => toast('err', e.message))
    api.gmail(name).then(setGmail).catch(() => undefined)
  }, [name, toast])
  useEffect(() => { load() }, [load])
  if (!info) return <p className="card text-sm">Loading…</p>

  const save = async (clear: string[] = []) => {
    try {
      const changed = Object.fromEntries(Object.entries(vals).filter(([k, v]) => v !== (info.values[k] ?? '')))
      const secrets = { ...(pw ? { SITE_ACCOUNT_PASSWORD: pw } : {}), ...(appPw ? { GMAIL_APP_PASSWORD: appPw } : {}) }
      const r = await api.saveAccounts(name, changed, secrets, clear)
      setInfo(r); setVals(r.values); setPw(''); setAppPw('')
      api.gmail(name).then(setGmail).catch(() => undefined)
      toast('ok', 'Saved. The next job uses these details.')
    } catch (e) { toast('err', (e as Error).message) }
  }
  const status = gmail?.status ?? 'not_connected'
  const field = (k: string, label: string, help: string, type = 'text') => (
    <label className="block text-sm" key={k}>{label}
      <input className="input mt-1 w-full" type={type} autoComplete="off" value={vals[k] ?? ''} onChange={(e) => setVals((p) => ({ ...p, [k]: e.target.value }))}
             placeholder={!vals[k] && info.sources[k] === 'shared file' ? 'using the value in share/.env' : ''} />
      <span className="text-xs">{help}</span>
    </label>
  )
  return (
    <div className="space-y-4">
      <section className="card space-y-3" aria-label="Company-site accounts">
        <h2 className="font-semibold">Company career sites</h2>
        <p className="text-xs">Many companies make you create an account before you can apply. The agent can do it for you. These details are kept only in this user's private folder. All of it is optional.</p>
        {PLAIN.map((f) => field(f.key, f.label, f.help, f.type))}
        <label className="block text-sm">Password for NEW accounts {info.secrets.SITE_ACCOUNT_PASSWORD && <span className="text-green-700">(saved)</span>}
          <input className="input mt-1 w-full" type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)}
                 placeholder={info.secrets.SITE_ACCOUNT_PASSWORD ? 'leave empty to keep the saved one' : 'leave empty: a strong different password is made for every site'} />
          <span className="text-xs">Recommended: leave it empty. A fixed password is reused on every new site, so one leak would expose all of them.</span>
        </label>
        {info.secrets.SITE_ACCOUNT_PASSWORD && <button className="btn-secondary text-xs" onClick={() => save(['SITE_ACCOUNT_PASSWORD'])}>Remove the saved password</button>}
      </section>

      <section className="card space-y-3" aria-label="Gmail">
        <h2 className="font-semibold">Gmail (verification emails)</h2>
        <p className="text-xs">When a company site sends a verification link or a code, the agent can read that email and carry on by itself. It only reads: it never sends, deletes or moves anything, and it never needs your Gmail password.</p>
        <p className="rounded bg-slate-50 p-2 text-sm dark:bg-slate-700" role="status" aria-label="Gmail status">
          Gmail: <b className={status === 'connected' ? 'text-green-700' : status === 'expired' ? 'text-red-700' : ''}>{GMAIL_TEXT[status]}</b>
          {gmail?.method === 'imap' && <> (through your app password)</>}{gmail?.method === 'browser' && <> (through a saved sign-in)</>}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <button className="btn-secondary text-xs" onClick={() => api.connectGmail(name).then(() => toast('ok', 'A Gmail window is opening: sign in there')).catch((e) => toast('err', e.message))}>
            {status === 'connected' ? 'Reconnect Gmail' : status === 'expired' ? 'Connect Gmail again' : 'Connect Gmail'}
          </button>
          <button className="btn-secondary text-xs" disabled={status === 'not_connected'} onClick={async () => {
            setTest(null)
            try {
              const r = await api.testGmail(name)
              setTest({ ok: r.ok, text: r.ok ? `${r.message ?? 'Gmail can be read.'}${r.latest ? ` Latest email: "${r.latest.subject}" from ${r.latest.sender}.` : ''}` : (r.error ?? 'Did not work') })
              api.gmail(name).then(setGmail).catch(() => undefined)
            } catch (e) { setTest({ ok: false, text: (e as Error).message }) }
          }}>Test Gmail</button>
          {test && <span className={`text-xs ${test.ok ? 'text-green-700' : 'text-red-700'}`} role="status">{test.text}</span>}
        </div>
        {field('GMAIL_ADDRESS', 'Gmail address (optional)', 'Only needed together with an app password.', 'email')}
        <label className="block text-sm">Google app password (optional) {info.secrets.GMAIL_APP_PASSWORD && <span className="text-green-700">(saved)</span>}
          <input className="input mt-1 w-full" type="password" autoComplete="new-password" value={appPw} onChange={(e) => setAppPw(e.target.value)}
                 placeholder={info.secrets.GMAIL_APP_PASSWORD ? 'leave empty to keep the saved one' : '16 letters from your Google account, Security, App passwords'} />
          <span className="text-xs">This is NOT your Gmail password. It is a separate 16-letter code you create at your Google account (needs 2-Step Verification, and IMAP switched on in Gmail). It is the most reliable way. Without it, use Connect Gmail.</span>
        </label>
        {info.secrets.GMAIL_APP_PASSWORD && <button className="btn-secondary text-xs" onClick={() => save(['GMAIL_APP_PASSWORD'])}>Remove the saved app password</button>}
      </section>
      <button className="btn-primary" onClick={() => save()}>Save these details</button>
    </div>
  )
}
