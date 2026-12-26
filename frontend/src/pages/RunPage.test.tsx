import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { vi } from 'vitest'
import RunPage from './RunPage'
import { ToastProvider } from '../components/ui'
import { api } from '../lib/api'
import type { ProfileCard } from '../lib/types'

const stats = { applied_today: 0, applied_total: 0, applied_naukri: 0, applied_linkedin: 0, needs_input: 0, queued: 0, skipped: 0, failed: 0, needs_review: 0, skip_reasons: [], last_run: null }
const ps = { applied_today: 0, applied_total: 0, queued: 0, skipped: 0, failed: 0, needs_review: 0, needs_input: 0, skip_reasons: [], last_run: null }
const card = (name: string, li = false, over: Partial<ProfileCard> = {}): ProfileCard => ({ name, display_name: name, status: 'idle', status_naukri: 'idle', status_linkedin: 'idle', paused: false,
  values: { li_enabled: li }, defaulted: [], by_platform: { naukri: ps, linkedin: ps },
  credentials: { email_set: true, password_set: true, linkedin_email_set: li, linkedin_password_set: li }, stats, ...over })

class FakeES { addEventListener() {} close() {} onopen = null; onerror = null }

beforeEach(() => {
  vi.stubGlobal('EventSource', FakeES)
  vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', true), card('bob')])
  vi.spyOn(api, 'runs').mockResolvedValue([])
  vi.spyOn(api, 'auto').mockResolvedValue({ active: false, min_interval_minutes: 5, max_interval_minutes: 1440 })
})
afterEach(() => vi.restoreAllMocks())

const setup = () => render(<ToastProvider><RunPage /></ToastProvider>)

describe('RunPage', () => {
  it('always applies for real, for several users in parallel (there is no preview mode)', async () => {
    const start = vi.spyOn(api, 'startRuns').mockResolvedValue([])
    setup()
    await userEvent.click(await screen.findByLabelText('alice'))
    await userEvent.click(screen.getByLabelText('bob'))
    expect(screen.queryByLabelText(/preview/i)).toBeNull()
    expect(screen.queryByText(/dry-run/i)).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: /start 2 runs \(applying for real\)/i }))
    expect(start).toHaveBeenCalledWith(['alice', 'bob'], 'all')
  })

  it('disables Start until someone is selected', async () => {
    setup()
    expect(await screen.findByRole('button', { name: /start\s+runs/i })).toBeDisabled()
  })

  it('starts a repeat schedule with the interval the user typed', async () => {
    const startAuto = vi.spyOn(api, 'startAuto').mockResolvedValue({ active: true, min_interval_minutes: 5, max_interval_minutes: 1440 })
    setup()
    await userEvent.click(await screen.findByLabelText('alice'))
    const every = screen.getByLabelText(/run again every/i)
    await userEvent.clear(every)
    await userEvent.type(every, '45')
    await userEvent.click(screen.getByRole('button', { name: /start repeating every 45 minutes \(applying for real\)/i }))
    expect(startAuto).toHaveBeenCalledWith(['alice'], 45, 'cycle')
  })

  it('refuses an interval that is too short', async () => {
    setup()
    await userEvent.click(await screen.findByLabelText('alice'))
    const every = screen.getByLabelText(/run again every/i)
    await userEvent.clear(every)
    await userEvent.type(every, '1')
    expect(screen.getByRole('alert', { name: '' })).toHaveTextContent(/at least 5 minutes/i)
    expect(screen.getByRole('button', { name: /start repeating/i })).toBeDisabled()
  })

  it('can repeat LinkedIn, or Naukri and LinkedIn together', async () => {
    const startAuto = vi.spyOn(api, 'startAuto').mockResolvedValue({ active: true, min_interval_minutes: 5, max_interval_minutes: 1440 })
    setup()
    await userEvent.click(await screen.findByLabelText('alice'))
    await userEvent.selectOptions(screen.getByLabelText(/what to repeat/i), 'both')
    await userEvent.click(screen.getByRole('button', { name: /start repeating/i }))
    expect(startAuto).toHaveBeenCalledWith(['alice'], 10, 'both')
  })

  it('has a LinkedIn tab: only users with LinkedIn on can be ticked, and it starts LinkedIn runs only', async () => {
    const start = vi.spyOn(api, 'startRuns').mockResolvedValue([])
    setup()
    await userEvent.click(await screen.findByRole('tab', { name: 'LinkedIn' }))
    expect(screen.getByLabelText('bob')).toBeDisabled()  // LinkedIn is off for bob
    await userEvent.click(screen.getByLabelText('alice'))
    expect(screen.getByRole('option', { name: /search & apply on linkedin/i })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /update naukri profile/i })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: /start 1 run/i }))
    expect(start).toHaveBeenCalledWith(['alice'], 'linkedin')
  })

  it('the both tab starts Naukri and LinkedIn together', async () => {
    const start = vi.spyOn(api, 'startRuns').mockResolvedValue([])
    setup()
    await userEvent.click(await screen.findByRole('tab', { name: 'Naukri + LinkedIn' }))
    await userEvent.click(screen.getByRole('button', { name: /select all/i }))
    await userEvent.click(screen.getByRole('button', { name: /start 2 runs/i }))
    expect(start).toHaveBeenCalledWith(['alice', 'bob'], 'both')
  })

  it('a user busy on one site can still be started on the other', async () => {
    vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', true, { status_naukri: 'running', status: 'running' })])
    setup()
    expect(await screen.findByLabelText('alice')).toBeDisabled()  // Naukri tab: busy there
    await userEvent.click(screen.getByRole('tab', { name: 'LinkedIn' }))
    expect(screen.getByLabelText('alice')).toBeEnabled()          // LinkedIn tab: free
  })

  it('shows one progress panel per running (user, site) with its own Stop', async () => {
    vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', true, { status_naukri: 'running', status_linkedin: 'running', status: 'running' })])
    vi.spyOn(api, 'runs').mockResolvedValue([
      { id: 'r1', profile: 'alice', platform: 'naukri', kind: 'cycle', status: 'running', detail: '' },
      { id: 'r2', profile: 'alice', platform: 'linkedin', kind: 'linkedin', status: 'running', detail: '' }])
    const stop = vi.spyOn(api, 'stopProfile').mockResolvedValue({ stopped: true })
    setup()
    expect(await screen.findByLabelText('Progress for alice on Naukri')).toBeInTheDocument()
    const li = screen.getByLabelText('Progress for alice on LinkedIn')
    await userEvent.click(within(li).getByRole('button', { name: 'Stop' }))
    expect(stop).toHaveBeenCalledWith('alice', 'linkedin')  // stopping LinkedIn does not stop Naukri
  })
})
