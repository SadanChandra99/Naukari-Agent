import { validateParams } from './validate'
import type { FieldSchema } from './types'

const f = (o: Partial<FieldSchema> & { key: string; type: FieldSchema['type'] }): FieldSchema =>
  ({ label: o.key, help: '', default: null, group: 'g', target: 'profile', ...o })

const schema = [
  f({ key: 'notice_period_days', type: 'integer', ge: 0, le: 180 }),
  f({ key: 'current_ctc_lpa', type: 'number', ge: 0, le: 500 }),
  f({ key: 'locations', type: 'list', max_length: 2 }),
  f({ key: 'experience_min', type: 'number', ge: 0, le: 40 }),
  f({ key: 'experience_max', type: 'number', ge: 0, le: 40 }),
]

describe('validateParams', () => {
  it('accepts empty (defaults) and valid values', () => {
    expect(validateParams(schema, {})).toEqual({})
    expect(validateParams(schema, { notice_period_days: 0, current_ctc_lpa: 12.5, locations: ['Pune'] })).toEqual({})
  })
  it('rejects out of range and non-integer values', () => {
    const e = validateParams(schema, { notice_period_days: 999, current_ctc_lpa: -1 })
    expect(e.notice_period_days).toMatch(/at most 180/)
    expect(e.current_ctc_lpa).toMatch(/at least 0/)
    expect(validateParams(schema, { notice_period_days: 2.5 }).notice_period_days).toMatch(/whole/)
  })
  it('limits list sizes and checks the experience range', () => {
    expect(validateParams(schema, { locations: ['a', 'b', 'c'] }).locations).toMatch(/At most 2/)
    expect(validateParams(schema, { experience_min: 8, experience_max: 3 }).experience_max).toMatch(/at least the minimum/)
  })
})
