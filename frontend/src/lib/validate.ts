import type { FieldSchema, Values } from './types'

/** Field-level errors for the preferences form (mirrors the backend's pydantic limits so the user gets instant feedback). */
export function validateParams(schema: FieldSchema[], values: Values): Record<string, string> {
  const errors: Record<string, string> = {}
  for (const f of schema) {
    const v = values[f.key]
    if (v === undefined || v === null || v === '') continue
    if (f.type === 'number' || f.type === 'integer') {
      const n = Number(v)
      if (Number.isNaN(n)) { errors[f.key] = 'Enter a number'; continue }
      if (f.type === 'integer' && !Number.isInteger(n)) errors[f.key] = 'Enter a whole number'
      else if (f.ge !== undefined && n < f.ge) errors[f.key] = `Must be at least ${f.ge}`
      else if (f.le !== undefined && n > f.le) errors[f.key] = `Must be at most ${f.le}`
    } else if (f.type === 'list') {
      const items = v as string[]
      if (f.max_length !== undefined && items.length > f.max_length) errors[f.key] = `At most ${f.max_length} items`
      else if (items.some((x) => x.length > 80)) errors[f.key] = 'Each item must be under 80 characters'
    } else if (f.type === 'text' && f.max_length !== undefined && String(v).length > f.max_length) {
      errors[f.key] = `At most ${f.max_length} characters`
    }
  }
  const lo = Number(values.experience_min), hi = Number(values.experience_max)
  if (values.experience_min != null && values.experience_max != null && !Number.isNaN(lo) && !Number.isNaN(hi) && lo > hi)
    errors.experience_max = 'Max experience must be at least the minimum'
  return errors
}

export const isImmediate = (n: unknown): boolean => Number(n) === 0

export type IntervalUnit = 'minutes' | 'hours'
/** "Run again every N minutes|hours" -> minutes + an error message ('' when fine). Backend limits: 5 minutes .. 24 hours. */
export function intervalMinutes(value: string, unit: IntervalUnit, min = 5, max = 1440): { minutes: number; error: string } {
  const n = Number(value)
  if (value.trim() === '' || Number.isNaN(n)) return { minutes: 0, error: 'Enter a number' }
  const minutes = Math.round(unit === 'hours' ? n * 60 : n)
  if (minutes < min) return { minutes, error: `At least ${min} minutes (a faster pace can get the account blocked)` }
  if (minutes > max) return { minutes, error: `At most ${max / 60} hours` }
  return { minutes, error: '' }
}
export const humanInterval = (m: number): string =>
  m % 60 === 0 ? `${m / 60} hour${m === 60 ? '' : 's'}` : m > 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} minutes`
