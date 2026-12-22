import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { vi } from 'vitest'
import RunPage from './RunPage'
import { ToastProvider } from '../components/ui'
import { api } from '../lib/api'
import type { ProfileCard } from '../lib/types'

const stats = { applied_today: 0, applied_total: 0, queued: 0, skipped: 0, failed: 0, needs_review: 0, skip_reasons: [], last_run: null }
const card = (name: string, dry_run_only: boolean): ProfileCard => ({ name, display_name: name, status: 'idle', paused: false, values: {}, defaulted: [],
  credentials: { email_set: true, password_set: true }, stats, dry_run_only })

class FakeES { addEventListener() {} close() {} onopen = null; onerror = null }

beforeEach(() => {
  vi.stubGlobal('EventSource', FakeES)
  vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', false), card('bob', true)])
  vi.spyOn(api, 'runs').mockResolvedValue([])
})
afterEach(() => vi.restoreAllMocks())

const setup = () => render(<ToastProvider><RunPage /></ToastProvider>)

describe('RunPage', () => {
  it('starts several users in parallel in dry-run by default', async () => {
    const start = vi.spyOn(api, 'startRuns').mockResolvedValue([])
    setup()
    await userEvent.click(await screen.findByLabelText('alice'))
    await userEvent.click(screen.getByLabelText('bob'))
    await userEvent.click(screen.getByRole('button', { name: /start 2 runs \(dry-run\)/i }))
    expect(start).toHaveBeenCalledWith(['alice', 'bob'], 'all', true, false)
  })

  it('needs typed confirmation for live mode and blocks unapproved users', async () => {
    const start = vi.spyOn(api, 'startRuns').mockResolvedValue([])
    setup()
    await userEvent.click(await screen.findByLabelText('bob'))
    await userEvent.click(screen.getByLabelText(/apply for real/i))
    const go = screen.getByRole('button', { name: /\(LIVE\)/ })
    expect(go).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/type live/i), 'LIVE')
    expect(go).toBeDisabled() // bob is not approved
    expect(screen.getByText(/not approved for live applying/i)).toBeInTheDocument()
    await userEvent.click(screen.getByLabelText('bob'))
    await userEvent.click(screen.getByLabelText('alice'))
    expect(go).toBeEnabled()
    await userEvent.click(go)
    await waitFor(() => expect(start).toHaveBeenCalledWith(['alice'], 'all', false, true))
  })

  it('disables Start until someone is selected', async () => {
    setup()
    expect(await screen.findByRole('button', { name: /start\s+runs/i })).toBeDisabled()
  })
})
