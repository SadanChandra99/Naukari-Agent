import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api } from '../lib/api'
import { validateParams } from '../lib/validate'
import PreferencesFields from '../components/PreferencesFields'
import CompanySites from '../components/CompanySites'
import { Toggle, useToast } from '../components/ui'
import type { CvPreview, FieldSchema, Values } from '../lib/types'

const STEPS_NEW = ['Resume', 'Naukri login', 'LinkedIn', 'Company sites', 'Preferences', 'Review'] as const
const STEPS_EDIT = ['Naukri login', 'LinkedIn', 'Company sites', 'Preferences', 'Review'] as const

export default function ProfileForm() {
  const { name: editing } = useParams()
  const nav = useNavigate()
  const toast = useToast()
  const steps = editing ? STEPS_EDIT : STEPS_NEW
  const [step, setStep] = useState(0)
  const [busy, setBusy] = useState(false)
  const [schema, setSchema] = useState<FieldSchema[]>([])
  const [name, setName] = useState(editing ?? '')
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<CvPreview | null>(null)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [credsSet, setCredsSet] = useState(false)
  const [liEmail, setLiEmail] = useState('')
  const [liPassword, setLiPassword] = useState('')
  const [liCredsSet, setLiCredsSet] = useState(false)
  const [values, setValues] = useState<Values>({})
  const [touched, setTouched] = useState<Set<string>>(new Set())
  const [startNow, setStartNow] = useState(!editing)   // search + apply right after saving
  const [repeat, setRepeat] = useState(!editing)       // and keep repeating on a schedule
  const [every, setEvery] = useState('10')
  const everyMin = Number(every)
  const everyBad = !Number.isInteger(everyMin) || everyMin < 5 || everyMin > 1440
  const errors = useMemo(() => validateParams(schema, values), [schema, values])
  const current = steps[step]

  useEffect(() => { api.schema().then(setSchema).catch((e) => toast('err', e.message)) }, [toast])
  useEffect(() => {
    if (!editing) return
    api.profile(editing).then((p) => {
      setValues(Object.fromEntries(Object.entries(p.values).filter(([k]) => !p.defaulted.includes(k) && k !== 'enabled')))
      setCredsSet(p.credentials.email_set && p.credentials.password_set)
      setLiCredsSet(p.credentials.linkedin_email_set && p.credentials.linkedin_password_set)
    }).catch((e) => toast('err', e.message))
  }, [editing, toast])

  const set = (k: string, v: unknown) => { setValues((p) => ({ ...p, [k]: v })); setTouched((t) => new Set(t).add(k)) }
  const reset = (k: string) => { setValues((p) => ({ ...p, [k]: null })); setTouched((t) => new Set(t).add(k)) }
  const run = async (fn: () => Promise<void>) => { setBusy(true); try { await fn() } catch (e) { toast('err', (e as Error).message) } finally { setBusy(false) } }

  const onFile = (f: File | null) => run(async () => {
    setFile(f); setPreview(null)
    if (!f) return
    const pv = await api.previewCv(f)
    setPreview(pv)
    if (!name) setName(pv.name.replace(/\s+/g, '_'))
    setValues((p) => ({ ...p, ...(pv.keywords.length ? { keywords: pv.keywords } : {}), ...(pv.location ? { location: pv.location } : {}) }))
    setTouched((t) => new Set([...t, ...(pv.keywords.length ? ['keywords'] : []), ...(pv.location ? ['location'] : [])]))
  })

  const next = () => run(async () => {
    if (current === 'Resume') {
      if (!file && !name.trim()) throw new Error('Upload a resume or type a name')
      const p = file ? await api.fromCv(file) : await api.createProfile(name.trim())
      setName(p.name); setCredsSet(false)
      // Show what the agent built from the CV (search titles, cities, experience range) so the user can review and edit it.
      setValues((prev) => ({ ...Object.fromEntries(Object.entries(p.values).filter(([k]) => !p.defaulted.includes(k) && k !== 'enabled')), ...prev }))
      toast('ok', `User ${p.display_name || p.name} created`)
    } else if (current === 'Naukri login') {
      if (email || password) {
        if (!email || !password) throw new Error('Enter both the email and the password')
        await api.setCredentials(name, email, password); setCredsSet(true); setPassword('')
      } else if (!credsSet) throw new Error('Enter the Naukri email and password (they stay on this computer)')
    } else if (current === 'LinkedIn') {
      if (liEmail || liPassword) {
        if (!liEmail || !liPassword) throw new Error('Enter both the LinkedIn email and the password, or leave both empty')
        await api.setCredentials(name, liEmail, liPassword, 'linkedin'); setLiCredsSet(true); setLiPassword('')
      }
      if (values.li_enabled && !liCredsSet && !(liEmail && liPassword)) throw new Error('Enter the LinkedIn email and password, or switch LinkedIn off')
    } else if (current === 'Preferences') {
      if (Object.keys(errors).length) throw new Error('Fix the highlighted fields first')
    }
    setStep((s) => s + 1)
  })

  const save = () => run(async () => {
    const patch: Values = {}
    touched.forEach((k) => { patch[k] = values[k] ?? null })
    await api.updateProfile(name, patch)
    const liOn = Boolean(values.li_enabled) && liCredsSet
    if (repeat) {
      // Join the schedule that is already on (starting a new one would replace it), keeping its interval and mode.
      const cur = await api.auto()
      const names = cur.active ? Array.from(new Set([...(cur.profiles ?? []), name])) : [name]
      const mins = cur.active ? (cur.interval_minutes ?? everyMin) : everyMin
      await api.startAuto(names, mins, liOn ? 'both' : cur.active ? (cur.kind ?? 'cycle') : 'cycle')
      toast('ok', `Saved. Searching and applying now, then every ${mins} min${cur.active ? ' (joined the schedule already running)' : ''}.`)
    } else if (startNow) {
      await api.startRuns([name], liOn ? 'both' : 'all')
      toast('ok', liOn ? 'Saved. Started applying on Naukri and LinkedIn.' : 'Saved. Started applying (profile update, search, apply).')
    } else {
      toast('ok', 'Saved. Press Start applying on the Dashboard.')
    }
    nav('/')
  })

  const changed = [...touched].filter((k) => values[k] != null)
  const missing = ['current_ctc_lpa', 'expected_ctc_lpa', 'notice_period_days'].filter((k) => values[k] == null)
  const noSearchTerms = !(Array.isArray(values.keywords) && values.keywords.length > 0)
  return (
    <div className="mx-auto max-w-2xl space-y-4">
      <h1 className="text-2xl font-bold">{editing ? `Edit ${editing}` : 'Add a user'}</h1>
      <ol className="flex gap-2 text-sm" aria-label="Steps">
        {steps.map((s, i) => (
          <li key={s} aria-current={i === step ? 'step' : undefined} className={`flex-1 rounded-md px-2 py-1 text-center ${i === step ? 'bg-indigo-600 text-white' : i < step ? 'bg-indigo-100 text-indigo-900' : 'bg-slate-200 dark:bg-slate-700'}`}>{i + 1}. {s}</li>
        ))}
      </ol>

      {current === 'Resume' && (
        <section className="card space-y-3">
          <label className="label" htmlFor="cv">Upload the resume (PDF or Word, up to 5 MB)</label>
          <input id="cv" type="file" accept=".pdf,.docx" className="input" onChange={(e) => onFile(e.target.files?.[0] ?? null)} />
          {preview && (
            <div className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-900" role="status">
              <p className="font-semibold">We found:</p>
              <p>{preview.name || '(name not found)'} · {preview.total_experience_years} yrs · {preview.current_role || 'role unknown'}{preview.current_company && ` at ${preview.current_company}`}</p>
              <p>Skills: {preview.skills.slice(0, 10).join(', ') || 'none detected'}</p>
              <p className="text-xs">Please double-check in the next steps. CTC, notice period and relocation are never read from a CV.</p>
            </div>
          )}
          {!file && (
            <>
              <p className="text-sm text-slate-500">…or skip the upload and enter the details by hand:</p>
              <label className="label" htmlFor="uname">User name (used as the folder name)</label>
              <input id="uname" className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Jane_Doe" />
            </>
          )}
        </section>
      )}

      {current === 'Naukri login' && (
        <section className="card space-y-3">
          <p className="text-sm text-slate-600 dark:text-slate-300">Stored only in this user's private folder on this computer. The password is never shown again.</p>
          {credsSet && <p className="text-sm font-medium text-emerald-700" role="status">✓ Login already saved. Leave blank to keep it.</p>}
          <label className="label" htmlFor="em">Naukri email</label>
          <input id="em" className="input" type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} />
          <label className="label" htmlFor="pw">Naukri password</label>
          <input id="pw" className="input" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </section>
      )}

      {current === 'LinkedIn' && (
        <section className="card space-y-3">
          <p className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900" role="note">
            <b>Read this first.</b> Automating LinkedIn can break its Terms of Service and may get an account restricted. This agent only searches and applies
            (it never edits your LinkedIn profile, never messages or connects with anyone), keeps the volume low and stops at any security check, but it cannot
            remove that risk. You use it at your own risk. Skip this step if you do not want LinkedIn applications.
          </p>
          <div className="flex items-start gap-3">
            <Toggle checked={Boolean(values.li_enabled)} onChange={(v) => set('li_enabled', v)} label="Apply on LinkedIn too" />
            <div className="text-sm"><p className="font-medium">Apply on LinkedIn too</p><p className="help">Uses LinkedIn Easy Apply and also follows "Apply" to company websites. Anything it needs to know is asked in "Needs your input", never guessed.</p></div>
          </div>
          {liCredsSet && <p className="text-sm font-medium text-emerald-700" role="status">✓ LinkedIn login already saved. Leave blank to keep it.</p>}
          <label className="label" htmlFor="liem">LinkedIn email</label>
          <input id="liem" className="input" type="email" autoComplete="off" value={liEmail} onChange={(e) => setLiEmail(e.target.value)} />
          <label className="label" htmlFor="lipw">LinkedIn password</label>
          <input id="lipw" className="input" type="password" autoComplete="new-password" value={liPassword} onChange={(e) => setLiPassword(e.target.value)} />
          <p className="help">Stored only in this user's private folder on this computer; never shown again. If LinkedIn asks for a security check, the run pauses and asks you to finish it in the browser window.</p>
        </section>
      )}

      {current === 'Company sites' && <CompanySites name={name} />}

      {current === 'Preferences' && <PreferencesFields schema={schema} values={values} errors={errors} onChange={set} onReset={reset} />}

      {current === 'Review' && (
        <section className="card space-y-3">
          <h2 className="font-semibold">Review</h2>
          {missing.length > 0 && (
            <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900" role="status">
              <p className="font-semibold">Not provided: {missing.map((k) => schema.find((f) => f.key === k)?.label ?? k).join(', ')}</p>
              <p>These are never guessed. A job whose screening questions ask for them is skipped instead of answered with a made-up value. Go back to Preferences to add them.</p>
            </div>
          )}
          {noSearchTerms && <p className="text-sm font-medium text-red-700" role="alert">Add at least one job title in Preferences, otherwise there is nothing to search for.</p>}
          {changed.length === 0 ? <p className="text-sm text-slate-500">No changes from what was read from the CV.</p> : (
            <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
              {changed.map((k) => <div key={k} className="contents"><dt className="text-slate-500">{schema.find((f) => f.key === k)?.label ?? k}</dt><dd>{Array.isArray(values[k]) ? (values[k] as string[]).join(', ') : String(values[k])}</dd></div>)}
            </dl>
          )}
          <div className="space-y-2 rounded-md border border-slate-200 p-3 dark:border-slate-600">
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={startNow || repeat} disabled={repeat} onChange={(e) => setStartNow(e.target.checked)} /> Start searching and applying as soon as I save</label>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={repeat} onChange={(e) => setRepeat(e.target.checked)} /> Keep repeating automatically (search, apply, share interest on early-access roles)</label>
            {repeat && (
              <div className="flex items-center gap-2 text-sm">
                <label htmlFor="every">Every</label>
                <input id="every" className="input w-24" inputMode="numeric" value={every} onChange={(e) => setEvery(e.target.value)} aria-invalid={everyBad} />
                <span>minutes (5 to 1440)</span>
                {everyBad && <span className="text-red-600" role="alert">Enter 5 to 1440</span>}
              </div>
            )}
            {(startNow || repeat) && <p className="help">Runs apply for real.</p>}
          </div>
        </section>
      )}

      <div className="flex justify-between">
        <button className="btn-secondary" disabled={busy} onClick={() => (step === 0 ? nav('/') : setStep((s) => s - 1))}>{step === 0 ? 'Cancel' : 'Back'}</button>
        {current === 'Review'
          ? <button className="btn-primary" disabled={busy || noSearchTerms || Object.keys(errors).length > 0 || (repeat && everyBad)} onClick={save}>{startNow || repeat ? 'Save and start' : 'Save user'}</button>
          : <button className="btn-primary" disabled={busy || (current === 'Preferences' && Object.keys(errors).length > 0)} onClick={next}>{busy ? 'Working…' : 'Next'}</button>}
      </div>
    </div>
  )
}
