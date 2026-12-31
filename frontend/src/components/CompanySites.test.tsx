import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { vi } from 'vitest'
import CompanySites from './CompanySites'
import { ToastProvider } from './ui'
import { api } from '../lib/api'
import type { AccountsInfo, GmailInfo } from '../lib/types'

const info = (over: Partial<AccountsInfo> = {}): AccountsInfo => ({
  values: { SITE_ACCOUNT_EMAIL: '', SITE_ACCOUNT_USERNAME: '', SITE_ACCOUNT_PHONE: '', GMAIL_ADDRESS: '' },
  secrets: { SITE_ACCOUNT_PASSWORD: false, GMAIL_APP_PASSWORD: false }, sources: {}, ...over,
})
const gm = (status: GmailInfo['status'], method: GmailInfo['method'] = 'browser'): GmailInfo => ({ connected: status !== 'not_connected', status, method })
const setup = () => render(<ToastProvider><CompanySites name="ann" /></ToastProvider>)
afterEach(() => vi.restoreAllMocks())

describe('CompanySites (Edit user)', () => {
  it('shows the Gmail status in plain words and offers Connect when not connected', async () => {
    vi.spyOn(api, 'accounts').mockResolvedValue(info())
    vi.spyOn(api, 'gmail').mockResolvedValue(gm('not_connected', ''))
    setup()
    expect(await screen.findByRole('status', { name: /gmail status/i })).toHaveTextContent('Gmail: Not connected')
    expect(screen.getByRole('button', { name: 'Connect Gmail' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Test Gmail' })).toBeDisabled()
  })

  it('an expired session asks to connect again', async () => {
    vi.spyOn(api, 'accounts').mockResolvedValue(info())
    vi.spyOn(api, 'gmail').mockResolvedValue(gm('expired'))
    setup()
    expect(await screen.findByRole('status', { name: /gmail status/i })).toHaveTextContent('Session expired: connect again')
    expect(screen.getByRole('button', { name: 'Connect Gmail again' })).toBeInTheDocument()
  })

  it('Test Gmail shows only the latest email subject and sender', async () => {
    vi.spyOn(api, 'accounts').mockResolvedValue(info())
    vi.spyOn(api, 'gmail').mockResolvedValue(gm('connected'))
    vi.spyOn(api, 'testGmail').mockResolvedValue({ ok: true, status: 'connected', message: 'Gmail can be read.', latest: { subject: 'Your code', sender: 'no-reply@acme.com' } })
    setup()
    await userEvent.click(await screen.findByRole('button', { name: 'Test Gmail' }))
    expect(await screen.findByText(/Latest email: "Your code" from no-reply@acme.com/)).toBeInTheDocument()
  })

  it('saves only what changed and sends passwords only when typed; never shows a saved one', async () => {
    vi.spyOn(api, 'accounts').mockResolvedValue(info({ secrets: { SITE_ACCOUNT_PASSWORD: true, GMAIL_APP_PASSWORD: false } }))
    vi.spyOn(api, 'gmail').mockResolvedValue(gm('connected'))
    const save = vi.spyOn(api, 'saveAccounts').mockResolvedValue(info())
    setup()
    expect(await screen.findByText('(saved)')).toBeInTheDocument()
    expect(screen.getByLabelText(/password for new accounts/i)).toHaveValue('')
    await userEvent.type(screen.getByLabelText(/email for company-site accounts/i), 'ann.jobs@example.org')
    await userEvent.type(screen.getByLabelText(/google app password/i), 'abcdefghijklmnop')
    await userEvent.click(screen.getByRole('button', { name: 'Save these details' }))
    expect(save).toHaveBeenCalledWith('ann', { SITE_ACCOUNT_EMAIL: 'ann.jobs@example.org' }, { GMAIL_APP_PASSWORD: 'abcdefghijklmnop' }, [])
  })

  it('the saved fixed password can be removed', async () => {
    vi.spyOn(api, 'accounts').mockResolvedValue(info({ secrets: { SITE_ACCOUNT_PASSWORD: true, GMAIL_APP_PASSWORD: false } }))
    vi.spyOn(api, 'gmail').mockResolvedValue(gm('connected'))
    const save = vi.spyOn(api, 'saveAccounts').mockResolvedValue(info())
    setup()
    await userEvent.click(await screen.findByRole('button', { name: 'Remove the saved password' }))
    expect(save).toHaveBeenCalledWith('ann', {}, {}, ['SITE_ACCOUNT_PASSWORD'])
  })
})
