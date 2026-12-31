import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { vi } from 'vitest'
import ActivityFeed, { groupMatches } from './ActivityFeed'
import JobsBoard from './JobsBoard'
import NeedsYouPanel from './NeedsYouPanel'
import ReasonChip from './ReasonChip'
import RightNow from './RightNow'
import SummaryPanel from './SummaryPanel'
import { ToastProvider } from './ui'
import { api } from '../lib/api'
import type { ActivityRow, BoardResponse, Now, ReasonJob, Summary } from '../lib/types'

class FakeES { static last: FakeES | null = null; handlers: Record<string, (m: MessageEvent) => void> = {}; onopen: (() => void) | null = null; onerror: (() => void) | null = null
  constructor() { FakeES.last = this }
  addEventListener(t: string, h: (m: MessageEvent) => void) { this.handlers[t] = h }
  emit(t: string, ev: object) { this.handlers[t]?.({ data: JSON.stringify(ev) } as MessageEvent) }
  close() {} }
beforeEach(() => { vi.stubGlobal('EventSource', FakeES) })
afterEach(() => vi.restoreAllMocks())
const wrap = (ui: React.ReactElement) => render(<ToastProvider><MemoryRouter>{ui}</MemoryRouter></ToastProvider>)

const job = (id: number, over: Partial<ReasonJob> = {}): ReasonJob => ({ id, profile: 'jane', platform: 'naukri', job_id: String(id), url: 'https://x/' + id, title: `Dev ${id}`, company: `Co${id}`,
  location: 'Pune', score: 41, status: 'skipped', reason: 'score 41 < 60', reason_code: 'low_match_score', reason_label: 'Low match', detail: '', created_at: '2026-01-01T10:00:00', updated_at: '2026-01-01T10:00:00', ...over })
const board = (jobs: ReasonJob[], total = jobs.length): BoardResponse => ({ total, jobs, limit: 15, offset: 0, counts: { applied: 2, waiting: 1, skipped: total, failed: 3, company_site: 0, queued: 4 } })
const row = (id: number, message: string, over: Partial<ActivityRow> = {}): ActivityRow => ({ id, profile: 'jane', platform: 'naukri', ts: 1000 + id, type: 'job', level: 'INFO', message, job_id: null, reason_code: null, reason_label: '', data: {}, ...over })

describe('Needs you', () => {
  it('shows a red banner with one direct action per item', async () => {
    vi.spyOn(api, 'attention').mockResolvedValue({ count: 2, blocking: 2, items: [
      { kind: 'question', profile: 'jane', display_name: 'Jane', platform: 'linkedin', level: 'warn', title: 'Needs your answer: "Citizen?"', text: 'Acme waits.', action: 'Answer now', link: '/questions?profile=jane', count: 1, job: '1' },
      { kind: 'captcha', profile: 'jane', display_name: 'Jane', platform: 'naukri', level: 'error', title: 'A CAPTCHA is waiting', text: 'Solve it.', action: 'Open the browser window', link: '', count: 1, job: '' }] })
    wrap(<NeedsYouPanel />)
    const box = await screen.findByRole('region', { name: 'Needs you' })
    expect(box).toHaveTextContent('2 things need you')
    expect(within(box).getByRole('link', { name: 'Answer now' })).toHaveAttribute('href', '/questions?profile=jane')
    expect(within(box).getByText('Open the browser window')).toBeInTheDocument()
  })
  it('is green when nothing is waiting, and says so when it cannot load', async () => {
    const spy = vi.spyOn(api, 'attention').mockResolvedValue({ count: 0, blocking: 0, items: [] })
    const { unmount } = wrap(<NeedsYouPanel />)
    expect(await screen.findByText('Nothing needs you right now.')).toBeInTheDocument()
    unmount()
    spy.mockRejectedValue(new Error('Cannot reach the backend'))
    wrap(<NeedsYouPanel />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the backend')
  })
  it('the Gmail item calls the connect handler instead of navigating', async () => {
    vi.spyOn(api, 'attention').mockResolvedValue({ count: 1, blocking: 1, items: [{ kind: 'gmail', profile: 'jane', display_name: 'Jane', platform: '', level: 'warn', title: 'Gmail expired', text: '', action: 'Reconnect Gmail', link: '/?connect_gmail=jane', count: 1, job: '' }] })
    const onGmail = vi.fn()
    wrap(<NeedsYouPanel onGmail={onGmail} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Reconnect Gmail' }))
    expect(onGmail).toHaveBeenCalledWith('jane')
  })
})

describe('ReasonChip', () => {
  it('never relies on colour alone: icon, label and a screen-reader word', () => {
    render(<><ReasonChip code="low_match_score" label="Low match" /><ReasonChip code="apply_button_missing" label="Apply button missing" /><ReasonChip code="captcha" label="CAPTCHA" /></>)
    expect(screen.getByText('Low match').closest('span')).toHaveTextContent('skipped: Low match')
    expect(screen.getByText('Apply button missing').closest('span')).toHaveTextContent('failed: Apply button missing')
    expect(screen.getByText('CAPTCHA').closest('span')).toHaveTextContent('needs you: CAPTCHA')
  })
})

describe('Right now', () => {
  const now = (o: Partial<Now>): Now => ({ phase: 'applying', label: 'Applying', detail: '', job: null, step: '', since: Date.now() / 1000 - 40, elapsed_s: 40, level: 'ok', next_run_at: null, ...o })
  it('says what, which job, which step and for how long', () => {
    render(<RightNow now={now({ job: { id: '1', title: 'Senior Engineer', company: 'Acme', url: '' }, step: '3/15' })} />)
    const el = screen.getByRole('status', { name: 'Right now' })
    expect(el).toHaveTextContent('Applying: Senior Engineer at Acme · step 3/15 · 4')
    expect(el.dataset.phase).toBe('applying')
  })
  it('shows the next round when waiting', () => {
    render(<RightNow now={now({ phase: 'waiting_next_round', label: 'Waiting for the next round', level: 'info', next_run_at: 1_900_000_000 })} />)
    expect(screen.getByRole('status', { name: 'Right now' })).toHaveTextContent(/Next round \d/)
  })
})

describe('Jobs board', () => {
  it('shows counts per tab, reason chips and the plain sentence, and filters by tab, text and reason', async () => {
    const spy = vi.spyOn(api, 'board').mockResolvedValue(board([job(1), job(2, { reason_code: 'company_excluded', reason_label: 'Company excluded', reason: 'company blacklisted (Infosys)' })]))
    const onTab = vi.fn()
    wrap(<JobsBoard profiles={['jane', 'ann']} tab="skipped" reason="" onTab={onTab} />)
    expect(await screen.findByText('company blacklisted (Infosys)')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Skipped (2)' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: 'Failed (3)' })).toBeInTheDocument()
    expect(screen.getByText('Company excluded')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: 'Failed (3)' }))
    expect(onTab).toHaveBeenCalledWith('failed')
    await userEvent.selectOptions(screen.getByLabelText('User'), 'ann')
    await userEvent.type(screen.getByLabelText('Search jobs'), 'Infosys')
    await vi.waitFor(() => expect(spy).toHaveBeenLastCalledWith(expect.objectContaining({ profile: 'ann', q: 'Infosys', tab: 'skipped', offset: 0 })))
  })
  it('a reason filter is shown as a removable chip and sent to the server', async () => {
    const spy = vi.spyOn(api, 'board').mockResolvedValue(board([job(1)]))
    const onTab = vi.fn()
    wrap(<JobsBoard profiles={[]} tab="skipped" reason="low_match_score" onTab={onTab} />)
    await screen.findByText('Dev 1')
    expect(spy).toHaveBeenCalledWith(expect.objectContaining({ reason_code: 'low_match_score' }))
    await userEvent.click(screen.getByRole('button', { name: 'Clear the reason filter' }))
    expect(onTab).toHaveBeenCalledWith('skipped', '')
  })
  it('paginates', async () => {
    const spy = vi.spyOn(api, 'board').mockResolvedValue(board([job(1)], 40))
    wrap(<JobsBoard profiles={[]} tab="skipped" reason="" onTab={vi.fn()} />)
    await screen.findByText('1–15 of 40')
    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    await vi.waitFor(() => expect(spy).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 15 })))
  })
  it('has explicit empty and error states', async () => {
    const spy = vi.spyOn(api, 'board').mockResolvedValue(board([]))
    const { unmount } = wrap(<JobsBoard profiles={[]} tab="failed" reason="" onTab={vi.fn()} />)
    expect(await screen.findByText('No jobs in this tab yet.')).toBeInTheDocument()
    unmount()
    spy.mockRejectedValue(new Error('offline'))
    wrap(<JobsBoard profiles={[]} tab="failed" reason="" onTab={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot load jobs: offline')
  })
  it('opens the drawer with the job timeline, and Retry re-queues the job', async () => {
    vi.spyOn(api, 'board').mockResolvedValue(board([job(7, { status: 'failed', reason_code: 'apply_button_missing', reason_label: 'Apply button missing', reason: 'apply button not found' })]))
    vi.spyOn(api, 'jobTimeline').mockResolvedValue({ job: job(7, { status: 'failed', reason_code: 'apply_button_missing', reason_label: 'Apply button missing', reason: 'apply button not found' }),
      timeline: [row(1, 'failed: Dev 7 @ Co7 - apply button not found', { reason_label: 'Apply button missing' })], questions: [], next: ['Open the job and finish it by hand, or retry it.'] })
    const retry = vi.spyOn(api, 'retryJob').mockResolvedValue({ requeued: true })
    wrap(<JobsBoard profiles={[]} tab="failed" reason="" onTab={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Details for Dev 7 at Co7' }))
    const drawer = await screen.findByRole('dialog', { name: 'Job details' })
    expect(await within(drawer).findByText(/failed: Dev 7 @ Co7/)).toBeInTheDocument()
    expect(within(drawer).getByText('Open the job and finish it by hand, or retry it.')).toBeInTheDocument()
    await userEvent.click(within(drawer).getByRole('button', { name: 'Retry' }))
    expect(retry).toHaveBeenCalledWith(7)
    await vi.waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })
})

describe('Why summary', () => {
  const summary: Summary = { range: '7d', counts: { applied: 5, waiting: 1, skipped: 42, failed: 2, company_site: 3, queued: 0 }, early_access_shared: 4, claude: null,
    skip_reasons: [{ code: 'low_match_score', label: 'Low match', n: 18 }, { code: 'location_mismatch', label: 'Location', n: 11 }, { code: 'company_excluded', label: 'Company excluded', n: 8 }, { code: 'duplicate', label: 'Duplicate', n: 5 }],
    failure_reasons: [{ code: 'apply_button_missing', label: 'Apply button missing', n: 2 }], review_reasons: [],
    applied_per_day: [{ day: '2026-01-01', n: 2 }, { day: '2026-01-02', n: 3 }] }
  it('states the totals in words and lets a reason filter the jobs board', async () => {
    const spy = vi.spyOn(api, 'summary').mockResolvedValue(summary)
    const onPick = vi.fn()
    wrap(<SummaryPanel onPick={onPick} />)
    expect(await screen.findByLabelText('Totals')).toHaveTextContent('5 applied · 42 skipped · 2 failed · 1 waiting for you · 3 company-site · 4 early-access interests shared')
    expect(screen.getByText(/42 skipped: 18 low match, 11 location, 8 company excluded, and others/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Low match/ }))
    expect(onPick).toHaveBeenCalledWith('skipped', 'low_match_score')
    await userEvent.click(screen.getByRole('button', { name: /Failed|Apply button missing/ }))
    expect(onPick).toHaveBeenLastCalledWith('failed', 'apply_button_missing')
    await userEvent.click(screen.getByRole('button', { name: 'Today' }))
    await vi.waitFor(() => expect(spy).toHaveBeenLastCalledWith('today', undefined))
  })
})

describe('Live activity', () => {
  it('filters by group on both live and stored lines', () => {
    const e = (type: string, message: string, level = 'INFO') => ({ type, message, level })
    expect(groupMatches('', e('log', 'x'))).toBe(true)
    expect(groupMatches('apply', e('job', 'applied: x'))).toBe(true)
    expect(groupMatches('apply', e('qa', 'Q&A'))).toBe(false)
    expect(groupMatches('errors', e('log', 'boom', 'WARNING'))).toBe(true)
    expect(groupMatches('gmail', e('agent', 'verification code read from your mailbox'))).toBe(true)
    expect(groupMatches('ai', e('log', 'AI unavailable: using rules'))).toBe(true)
    expect(groupMatches('company_site', e('agent', 'Filled 6 fields'))).toBe(true)
  })
  it('shows stored history, streams new events on top, filters and loads older lines', async () => {
    const spy = vi.spyOn(api, 'activity').mockResolvedValue(Array.from({ length: 50 }, (_, i) => row(100 - i, i === 0 ? 'Submitted: confirmation seen' : `older ${i}`)))
    wrap(<ActivityFeed site="naukri" bothSites={false} />)
    expect(await screen.findByText(/Submitted: confirmation seen/)).toBeInTheDocument()
    FakeES.last!.emit('agent', { id: 9, ts: Date.now() / 1000, profile: 'jane', type: 'agent', level: 'INFO', message: 'agent step: Filled 6 fields', data: { platform: 'naukri' } })
    expect(await screen.findByText(/Filled 6 fields/)).toBeInTheDocument()
    FakeES.last!.emit('agent', { id: 10, ts: Date.now() / 1000, profile: 'jane', type: 'agent', level: 'INFO', message: 'agent step: LinkedIn thing', data: { platform: 'linkedin' } })
    expect(screen.queryByText(/LinkedIn thing/)).not.toBeInTheDocument()  // the other site is hidden unless "both sites"
    await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
    expect(spy).toHaveBeenLastCalledWith(expect.objectContaining({ before: 51 }))
    spy.mockResolvedValue([])
    await userEvent.click(screen.getByRole('button', { name: 'Errors' }))
    await vi.waitFor(() => expect(spy).toHaveBeenLastCalledWith(expect.objectContaining({ group: 'errors' })))
    expect(await screen.findByText('Nothing in this filter yet.')).toBeInTheDocument()
  })
  it('pausing freezes the list and says when the stream is reconnecting', async () => {
    vi.spyOn(api, 'activity').mockResolvedValue([])
    wrap(<ActivityFeed site="naukri" bothSites />)
    expect(await screen.findByText('Nothing yet. Start a run to see what the agent does.')).toBeInTheDocument()
    expect(screen.getByText('○ reconnecting…')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Pause' }))
    FakeES.last!.emit('run', { id: 1, ts: Date.now() / 1000, profile: 'jane', type: 'run', level: 'INFO', message: 'Run started (cycle)', data: {} })
    expect(screen.queryByText(/Run started/)).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Resume' }))
    expect(await screen.findByText(/Run started/)).toBeInTheDocument()
  })
})
