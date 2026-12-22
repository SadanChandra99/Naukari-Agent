import { createContext, useCallback, useContext, useId, useState, type ReactNode } from 'react'
import type { Status, RunStatus } from '../lib/types'

// ---------- toasts ----------
type Toast = { id: number; kind: 'ok' | 'err'; text: string }
const ToastCtx = createContext<(kind: Toast['kind'], text: string) => void>(() => undefined)
export const useToast = () => useContext(ToastCtx)

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([])
  const push = useCallback((kind: Toast['kind'], text: string) => {
    const id = Date.now() + Math.random()
    setItems((p) => [...p, { id, kind, text }])
    setTimeout(() => setItems((p) => p.filter((t) => t.id !== id)), kind === 'err' ? 8000 : 4000)
  }, [])
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="fixed bottom-4 right-4 z-50 flex w-80 flex-col gap-2" role="status" aria-live="polite">
        {items.map((t) => (
          <div key={t.id} className={`rounded-lg px-4 py-3 text-sm shadow-lg ${t.kind === 'ok' ? 'bg-emerald-600 text-white' : 'bg-red-600 text-white'}`}>{t.text}</div>
        ))}
      </div>
    </ToastCtx.Provider>
  )
}

// ---------- small widgets ----------
const STATUS_STYLE: Record<string, string> = {
  idle: 'bg-slate-200 text-slate-700 dark:bg-slate-700 dark:text-slate-200',
  queued: 'bg-sky-100 text-sky-800', running: 'bg-emerald-100 text-emerald-800', done: 'bg-emerald-100 text-emerald-800',
  needs_human: 'bg-amber-100 text-amber-900', paused: 'bg-amber-100 text-amber-900', stopped: 'bg-slate-200 text-slate-700',
  error: 'bg-red-100 text-red-800', failed: 'bg-red-100 text-red-800', blocked: 'bg-red-100 text-red-800', disabled: 'bg-slate-200 text-slate-500',
}
const STATUS_TEXT: Record<string, string> = { needs_human: 'needs you (CAPTCHA/OTP)', blocked: 'paused: Naukri block suspected' }

export function StatusBadge({ status }: { status: Status | RunStatus }) {
  return <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-semibold ${STATUS_STYLE[status] ?? STATUS_STYLE.idle}`}>{STATUS_TEXT[status] ?? status}</span>
}

export function ModeBadge({ dryRun }: { dryRun: boolean }) {
  return dryRun
    ? <span className="rounded bg-sky-100 px-2 py-0.5 text-xs font-bold text-sky-800" title="Nothing is submitted">DRY-RUN</span>
    : <span className="rounded bg-red-600 px-2 py-0.5 text-xs font-bold text-white" title="Applications are really submitted">LIVE</span>
}

export function Avatar({ name }: { name: string }) {
  const initials = name.split(/[\s_]+/).filter(Boolean).slice(0, 2).map((p) => p[0].toUpperCase()).join('')
  return <div aria-hidden className="flex h-10 w-10 items-center justify-center rounded-full bg-indigo-600 text-sm font-bold text-white">{initials || '?'}</div>
}

export function Toggle({ checked, onChange, label }: { checked: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label} onClick={() => onChange(!checked)}
      className={`relative h-6 w-11 shrink-0 rounded-full transition ${checked ? 'bg-indigo-600' : 'bg-slate-300 dark:bg-slate-600'} focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500`}>
      <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white transition ${checked ? 'left-[22px]' : 'left-0.5'}`} />
    </button>
  )
}

export function ChipInput({ value, onChange, label, placeholder, ordered = false }:
  { value: string[]; onChange: (v: string[]) => void; label: string; placeholder?: string; ordered?: boolean }) {
  const [text, setText] = useState('')
  const id = useId()
  const add = () => {
    const parts = text.split(',').map((s) => s.trim()).filter(Boolean)
    if (parts.length) onChange([...new Set([...value, ...parts])])
    setText('')
  }
  const move = (i: number, d: number) => { const n = [...value]; [n[i], n[i + d]] = [n[i + d], n[i]]; onChange(n) }
  return (
    <div>
      <ul className="mb-2 flex flex-wrap gap-2" aria-label={`${label} list`}>
        {value.map((v, i) => (
          <li key={v} className="flex items-center gap-1 rounded-full bg-indigo-100 px-3 py-1 text-sm text-indigo-900 dark:bg-indigo-900 dark:text-indigo-100">
            {ordered && i === 0 && <span className="rounded bg-indigo-600 px-1 text-[10px] font-bold text-white">PRIMARY</span>}
            {v}
            {ordered && i > 0 && <button type="button" className="px-0.5" aria-label={`Move ${v} earlier`} onClick={() => move(i, -1)}>↑</button>}
            {ordered && i < value.length - 1 && <button type="button" className="px-0.5" aria-label={`Move ${v} later`} onClick={() => move(i, 1)}>↓</button>}
            <button type="button" className="px-0.5 font-bold" aria-label={`Remove ${v}`} onClick={() => onChange(value.filter((x) => x !== v))}>×</button>
          </li>
        ))}
      </ul>
      <div className="flex gap-2">
        <input id={id} className="input" aria-label={label} value={text} placeholder={placeholder ?? 'Type and press Enter'}
          onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add() } }} />
        <button type="button" className="btn-secondary" onClick={add}>Add</button>
      </div>
    </div>
  )
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="card py-10 text-center"><p className="text-lg font-semibold">{title}</p><div className="mt-2 text-sm text-slate-500 dark:text-slate-400">{children}</div></div>
}
