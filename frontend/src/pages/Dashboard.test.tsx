import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { vi } from 'vitest'
import Dashboard from './Dashboard'
import { ToastProvider } from '../components/ui'
import { api } from '../lib/api'
import type { PlatformStats, ProfileCard } from '../lib/types'

const ps = (over: Partial<PlatformStats> = {}): PlatformStats => ({ applied_today: 0, applied_total: 0, queued: 0, skipped: 0, failed: 0, needs_review: 0, needs_input: 0, skip_reasons: [], last_run: null, ...over })
const stats = { applied_today: 0, applied_total: 0, applied_naukri: 0, applied_linkedin: 0, needs_input: 0, queued: 0, skipped: 0, failed: 0, needs_review: 0, skip_reasons: [], last_run: null }
const card = (name: string, over: Partial<ProfileCard> = {}, li = true): ProfileCard => ({
  name, display_name: name, status: 'idle', status_naukri: 'idle', status_linkedin: 'idle', paused: false, values: { li_enabled: li }, defaulted: [],
  by_platform: { naukri: ps({ applied_total: 11, applied_today: 2 }), linkedin: ps({ applied_total: 4, applied_today: 1, needs_input: 2 }) },
  credentials: { email_set: true, password_set: true, linkedin_email_set: li, linkedin_password_set: li }, stats, ...over })

class FakeES { addEventListener() {} close() {} onopen = null; onerror = null }
beforeEach(() => {
  vi.stubGlobal('EventSource', FakeES)
  vi.spyOn(api, 'check').mockResolvedValue([])
  vi.spyOn(api, 'auto').mockResolvedValue({ active: false, min_interval_minutes: 5, max_interval_minutes: 1440 })
  vi.spyOn(api, 'jobs').mockResolvedValue([])
  vi.spyOn(api, 'attention').mockResolvedValue({ count: 0, blocking: 0, items: [] })
  vi.spyOn(api, 'summary').mockResolvedValue({ range: '7d', counts: { applied: 0, waiting: 0, skipped: 0, failed: 0, company_site: 0, queued: 0 }, skip_reasons: [], failure_reasons: [], review_reasons: [], applied_per_day: [], early_access_shared: 0, claude: null })
  vi.spyOn(api, 'board').mockResolvedValue({ total: 0, jobs: [], limit: 15, offset: 0, counts: { applied: 0, waiting: 0, skipped: 0, failed: 0, company_site: 0, queued: 0 } })
  vi.spyOn(api, 'activity').mockResolvedValue([])
  vi.spyOn(api, 'profiles').mockResolvedValue([card('alice'), card('bob', {}, false)])
})
afterEach(() => vi.restoreAllMocks())
const setup = (path = '/') => render(<ToastProvider><MemoryRouter initialEntries={[path]}><Dashboard /></MemoryRouter></ToastProvider>)
const articleFor = (label: string) => screen.getByRole('article', { name: label })

describe('Dashboard tabs', () => {
  it('shows Naukri numbers on the Naukri tab and LinkedIn numbers on the LinkedIn tab', async () => {
    setup()
    const nk = await screen.findByRole('article', { name: 'Naukri for alice' })
    expect(within(nk).getByText('11')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: /^LinkedIn/ }))
    const li = await screen.findByRole('article', { name: 'LinkedIn for alice' })
    expect(within(li).getByText('4')).toBeInTheDocument()
    expect(within(li).getByText(/2 jobs waiting for your answer/)).toBeInTheDocument()
    expect(within(articleFor('LinkedIn for bob')).getByText(/LinkedIn is off for this user/)).toBeInTheDocument()
    expect(within(articleFor('LinkedIn for bob')).getByRole('button', { name: 'Start LinkedIn' })).toBeDisabled()
  })

  it('each site has its own status, Start and Stop: LinkedIn can run while Naukri is idle, and vice versa', async () => {
    const start = vi.spyOn(api, 'startRuns').mockResolvedValue([])
    const stop = vi.spyOn(api, 'stopProfile').mockResolvedValue({ stopped: true })
    vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', { status_linkedin: 'running', status: 'running' })])
    setup()
    expect(await screen.findByRole('button', { name: 'Start Naukri' })).toBeEnabled()  // Naukri idle although LinkedIn runs
    await userEvent.click(screen.getByRole('button', { name: 'Start Naukri' }))
    expect(start).toHaveBeenCalledWith(['alice'], 'all')
    await userEvent.click(screen.getByRole('tab', { name: /LinkedIn/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Stop LinkedIn' }))
    expect(stop).toHaveBeenCalledWith('alice', 'linkedin')  // only the LinkedIn run
  })

  it('tab labels count what is running on that site', async () => {
    vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', { status_linkedin: 'running' }), card('carol', { status_linkedin: 'running', status_naukri: 'running' })])
    setup()
    expect(await screen.findByRole('tab', { name: 'Naukri (1 running)' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'LinkedIn (2 running)' })).toBeInTheDocument()
  })

  it('bulk buttons start every idle, eligible user in parallel on the chosen site, or on both sites', async () => {
    const start = vi.spyOn(api, 'startRuns').mockResolvedValue([])
    vi.spyOn(api, 'profiles').mockResolvedValue([card('alice'), card('bob', {}, false), card('dan', { status_linkedin: 'running' })])
    setup('/?site=linkedin')
    await userEvent.click(await screen.findByRole('button', { name: /start all on linkedin \(1\)/i }))  // bob: LinkedIn off, dan: busy
    expect(start).toHaveBeenLastCalledWith(['alice'], 'linkedin')
    await userEvent.click(screen.getByRole('button', { name: /run everyone on both sites \(2\)/i }))  // dan is busy on LinkedIn
    expect(start).toHaveBeenLastCalledWith(['alice', 'bob'], 'both')
  })

  it('stop all only touches the current site', async () => {
    const stop = vi.spyOn(api, 'stopProfile').mockResolvedValue({ stopped: true })
    vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', { status_naukri: 'running', status_linkedin: 'running' }), card('carol', { status_naukri: 'running' })])
    setup()
    await userEvent.click(await screen.findByRole('button', { name: /stop all on naukri/i }))
    expect(stop).toHaveBeenCalledTimes(2)
    expect(stop).toHaveBeenCalledWith('alice', 'naukri')
    expect(stop).toHaveBeenCalledWith('carol', 'naukri')
  })

  it('says what the agent found and why the last run failed, so "0 applied" is explainable', async () => {
    const by = { naukri: ps(), linkedin: ps({ queued: 3, skipped: 40, failed: 1, last_run: { kind: 'linkedin', status: 'failed', detail: 'challenge: LinkedIn login form not found', created_at: '2026-12-24T11:25:33' } }) }
    vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', { by_platform: by })])
    setup('/?site=linkedin')
    const found = await screen.findByLabelText('What the agent found')
    expect(found).toHaveTextContent('3 waiting to apply')
    expect(found).toHaveTextContent('40 skipped')
    expect(screen.getByText(/Last run: linkedin - failed \(challenge: LinkedIn login form not found\)/)).toBeInTheDocument()
  })

  it('each card says what the agent is doing right now and what happened today, and the page shows the needs-you banner, summary, board and feed', async () => {
    const now = { phase: 'applying' as const, label: 'Applying', detail: '', job: { id: '1', title: 'Senior Engineer', company: 'Acme', url: '' }, step: '3/15', since: Date.now() / 1000 - 40, elapsed_s: 40, level: 'ok' as const, next_run_at: null }
    vi.spyOn(api, 'profiles').mockResolvedValue([card('alice', { status_naukri: 'running', now: { naukri: now, linkedin: { ...now, phase: 'idle', label: 'Idle', job: null, step: '', level: 'info' } },
      today: { naukri: { applied: 3, skipped: 9, failed: 1, waiting: 2, early_access: 4 }, linkedin: { applied: 0, skipped: 0, failed: 0, waiting: 0, early_access: 0 } } })])
    vi.spyOn(api, 'attention').mockResolvedValue({ count: 1, blocking: 1, items: [{ kind: 'question', profile: 'alice', display_name: 'alice', platform: 'naukri', level: 'warn', title: 'Needs your answer: "Visa?"', text: '', action: 'Answer now', link: '/questions?profile=alice', count: 1, job: '1' }] })
    setup()
    const nk = await screen.findByRole('article', { name: 'Naukri for alice' })
    expect(within(nk).getByRole('status', { name: 'Right now' })).toHaveTextContent('Applying: Senior Engineer at Acme · step 3/15')
    expect(within(nk).queryByLabelText('Why the agent is not applying')).not.toBeInTheDocument()  // running: no "why idle" line
    expect(within(nk).getByLabelText('Today')).toHaveTextContent('3 applied · 9 skipped · 1 failed · 2 waiting for you · 4 early-access interests')
    expect(await screen.findByRole('region', { name: 'Needs you' })).toHaveTextContent('Needs your answer: "Visa?"')
    expect(screen.getByLabelText('Why summary')).toBeInTheDocument()
    expect(screen.getByLabelText('Jobs board')).toBeInTheDocument()
    expect(screen.getByLabelText('Live activity')).toBeInTheDocument()
  })
})
