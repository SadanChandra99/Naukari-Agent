import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api } from '../lib/api'
import { validateParams } from '../lib/validate'
import PreferencesFields from '../components/PreferencesFields'
import { Toggle, useToast } from '../components/ui'
import type { CvPreview, FieldSchema, Values } from '../lib/types'

const STEPS_NEW = ['Resume', 'Naukri login', 'Preferences', 'Review'] as const
const STEPS_EDIT = ['Naukri login', 'Preferences', 'Review'] as const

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
  const [values, setValues] = useState<Values>({})
  const [touched, setTouched] = useState<Set<string>>(new Set())
  const [approved, setApproved] = useState(false)
  const errors = useMemo(() => validateParams(schema, values), [schema, values])
  const current = steps[step]

  useEffect(() => { api.schema().then(setSchema).catch((e) => toast('err', e.message)) }, [toast])
  useEffect(() => {
    if (!editing) return
    api.profile(editing).then((p) => {
      setValues(Object.fromEntries(Object.entries(p.values).filter(([k]) => !p.defaulted.includes(k) && !['approved', 'enabled'].includes(k))))
      setCredsSet(p.credentials.email_set && p.credentials.password_set)
      setApproved(Boolean(p.values.approved))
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
      toast('ok', `User ${p.display_name || p.name} created`)
    } else if (current === 'Naukri login') {
      if (email || password) {
        if (!email || !password) throw new Error('Enter both the email and the password')
        await api.setCredentials(name, email, password); setCredsSet(true); setPassword('')
      } else if (!credsSet) throw new Error('Enter the Naukri email and password (they stay on this computer)')
    } else if (current === 'Preferences') {
      if (Object.keys(errors).length) throw new Error('Fix the highlighted fields first')
    }
    setStep((s) => s + 1)
  })

  const save = () => run(async () => {
    const patch: Values = {}
    touched.forEach((k) => { patch[k] = values[k] ?? null })
    patch.approved = approved
    await api.updateProfile(name, patch)
    toast('ok', approved ? 'Saved. This user may apply for real when you start a live run.' : 'Saved. Runs stay in dry-run until you approve this user.')
    nav('/')
  })

  const changed = [...touched].filter((k) => values[k] != null)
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

      {current === 'Preferences' && <PreferencesFields schema={schema} values={values} errors={errors} onChange={set} onReset={reset} />}

      {current === 'Review' && (
        <section className="card space-y-3">
          <h2 className="font-semibold">Review</h2>
          {changed.length === 0 ? <p className="text-sm text-slate-500">No changes: defaults will be used (CTC 15 LPA, immediate joiner, willing to relocate, Hyderabad first).</p> : (
            <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
              {changed.map((k) => <div key={k} className="contents"><dt className="text-slate-500">{schema.find((f) => f.key === k)?.label ?? k}</dt><dd>{Array.isArray(values[k]) ? (values[k] as string[]).join(', ') : String(values[k])}</dd></div>)}
            </dl>
          )}
          <div className="flex items-start gap-3 rounded-md border border-slate-200 p-3 dark:border-slate-600">
            <Toggle checked={approved} onChange={setApproved} label="Allow this user to apply for real" />
            <div className="text-sm"><p className="font-medium">Allow this user to apply for real</p>
              <p className="help">Off (recommended at first): every run is a dry-run, nothing is submitted. You still have to choose LIVE and confirm on the Run page.</p></div>
          </div>
        </section>
      )}

      <div className="flex justify-between">
        <button className="btn-secondary" disabled={busy} onClick={() => (step === 0 ? nav('/') : setStep((s) => s - 1))}>{step === 0 ? 'Cancel' : 'Back'}</button>
        {current === 'Review'
          ? <button className="btn-primary" disabled={busy || Object.keys(errors).length > 0} onClick={save}>Save user</button>
          : <button className="btn-primary" disabled={busy || (current === 'Preferences' && Object.keys(errors).length > 0)} onClick={next}>{busy ? 'Working…' : 'Next'}</button>}
      </div>
    </div>
  )
}
