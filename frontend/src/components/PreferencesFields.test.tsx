import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import PreferencesFields from './PreferencesFields'
import { validateParams } from '../lib/validate'
import type { FieldSchema, Values } from '../lib/types'

const schema: FieldSchema[] = [
  { key: 'notice_period_days', label: 'Notice period (days)', help: '0 = immediate joiner.', type: 'integer', default: 0, group: 'Your details', target: 'profile', ge: 0, le: 180 },
  { key: 'current_ctc_lpa', label: 'Current CTC (LPA)', help: '', type: 'number', default: 15, group: 'Your details', target: 'profile', ge: 0, le: 500 },
  { key: 'locations', label: 'Search locations', help: '', type: 'list', default: ['Hyderabad'], group: 'Where', target: 'search' },
]

function Harness({ onSet }: { onSet: (k: string, v: unknown) => void }) {
  const [values, setValues] = useState<Values>({})
  return <PreferencesFields schema={schema} values={values} errors={validateParams(schema, values)}
    onChange={(k, v) => { onSet(k, v); setValues((p) => ({ ...p, [k]: v })) }} onReset={(k) => setValues((p) => ({ ...p, [k]: null }))} />
}

it('shows defaults, validates inline, and supports reset to default', async () => {
  const onSet = vi.fn()
  render(<Harness onSet={onSet} />)
  expect(screen.getByText(/Using default \(15\)/)).toBeInTheDocument()
  const ctc = screen.getByLabelText('Current CTC (LPA)')
  await userEvent.type(ctc, '-3')
  expect(await screen.findByRole('alert')).toHaveTextContent(/at least 0/)
  await userEvent.clear(ctc)
  await userEvent.type(ctc, '12')
  expect(screen.queryByRole('alert')).toBeNull()
  await userEvent.click(screen.getByRole('button', { name: /reset to default \(15\)/i }))
  expect(screen.getByText(/Using default \(15\)/)).toBeInTheDocument()
})

it('immediate-joiner checkbox sets notice to 0 and back', async () => {
  const onSet = vi.fn()
  render(<Harness onSet={onSet} />)
  const cb = screen.getByLabelText(/immediate joiner/i)
  expect(cb).toBeChecked()
  await userEvent.click(cb)
  expect(onSet).toHaveBeenLastCalledWith('notice_period_days', 30)
})

it('location list: add, reorder (first = primary) and remove', async () => {
  const onSet = vi.fn()
  render(<Harness onSet={onSet} />)
  const box = screen.getByLabelText('Search locations')
  await userEvent.type(box, 'Pune, Chennai{Enter}')
  expect(onSet).toHaveBeenLastCalledWith('locations', ['Pune', 'Chennai'])
  await userEvent.click(screen.getByRole('button', { name: 'Move Chennai earlier' }))
  expect(onSet).toHaveBeenLastCalledWith('locations', ['Chennai', 'Pune'])
  await userEvent.click(screen.getByRole('button', { name: 'Remove Pune' }))
  expect(onSet).toHaveBeenLastCalledWith('locations', ['Chennai'])
})
