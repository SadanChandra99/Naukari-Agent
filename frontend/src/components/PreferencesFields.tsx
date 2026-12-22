import { useId } from 'react'
import { ChipInput, Toggle } from './ui'
import { isImmediate } from '../lib/validate'
import type { FieldSchema, Values } from '../lib/types'

const HIDDEN = new Set(['approved', 'enabled'])
const ORDERED = new Set(['preferred_locations', 'locations'])
const showDefault = (d: unknown): string => (Array.isArray(d) ? d.join(', ') || 'none' : d === null || d === undefined ? 'none' : String(d))

function Field({ f, value, error, onChange, onReset }: { f: FieldSchema; value: unknown; error?: string; onChange: (v: unknown) => void; onReset: () => void }) {
  const id = useId()
  const isDefault = value === undefined || value === null
  const body = (() => {
    if (f.type === 'boolean') return <Toggle checked={Boolean(value ?? f.default)} onChange={onChange} label={f.label} />
    if (f.type === 'list') return <ChipInput label={f.label} value={(value as string[] | undefined) ?? []} onChange={onChange} ordered={ORDERED.has(f.key)} />
    if (f.key === 'notice_period_days') {
      const n = Number(value ?? f.default ?? 0)
      return (
        <div className="space-y-2">
          <div className="flex items-center gap-3">
            <input id={id} className="input w-28" type="number" min={f.ge} max={f.le} value={n} onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))} aria-describedby={`${id}-h`} />
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={isImmediate(n)} onChange={(e) => onChange(e.target.checked ? 0 : 30)} /> Immediate joiner</label>
          </div>
          <input type="range" aria-label="Notice period slider" min={f.ge ?? 0} max={f.le ?? 180} step={5} value={n} onChange={(e) => onChange(Number(e.target.value))} className="w-full" />
        </div>
      )
    }
    return (
      <input id={id} className="input" aria-describedby={`${id}-h`} aria-invalid={!!error} type={f.type === 'text' ? 'text' : 'number'} step={f.type === 'integer' ? 1 : 0.5}
        min={f.ge} max={f.le} value={(value as string | number | undefined) ?? ''} placeholder={`Default: ${showDefault(f.default)}`}
        onChange={(e) => onChange(e.target.value === '' ? null : f.type === 'text' ? e.target.value : Number(e.target.value))} />
    )
  })()
  return (
    <div>
      {f.type === 'list' || f.type === 'boolean' ? <span className="label">{f.label}</span> : <label className="label" htmlFor={id}>{f.label}</label>}
      {body}
      <p id={`${id}-h`} className="help">
        {f.help} {isDefault ? <span>Using default ({showDefault(f.default)}).</span> : <button type="button" className="underline" onClick={onReset}>Reset to default ({showDefault(f.default)})</button>}
      </p>
      {error && <p className="error" role="alert">{error}</p>}
    </div>
  )
}

export default function PreferencesFields({ schema, values, errors, onChange, onReset }:
  { schema: FieldSchema[]; values: Values; errors: Record<string, string>; onChange: (k: string, v: unknown) => void; onReset: (k: string) => void }) {
  const groups = [...new Set(schema.filter((f) => !HIDDEN.has(f.key)).map((f) => f.group))]
  return (
    <div className="space-y-6">
      {groups.map((g) => (
        <fieldset key={g} className="card space-y-4">
          <legend className="px-1 text-sm font-semibold uppercase tracking-wide text-indigo-700 dark:text-indigo-300">{g}</legend>
          {schema.filter((f) => f.group === g && !HIDDEN.has(f.key)).map((f) => (
            <Field key={f.key} f={f} value={values[f.key]} error={errors[f.key]} onChange={(v) => onChange(f.key, v)} onReset={() => onReset(f.key)} />
          ))}
        </fieldset>
      ))}
    </div>
  )
}
