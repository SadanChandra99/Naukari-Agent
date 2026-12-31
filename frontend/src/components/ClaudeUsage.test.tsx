import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { vi } from 'vitest'
import ClaudeUsage from './ClaudeUsage'
import { api } from '../lib/api'
import type { MachineSettings } from '../lib/types'

const mk = (provider: string, used: number, limit: number): MachineSettings => ({
  values: { 'llm.provider': provider, 'llm.fallback_chain': [] }, saved: [], secrets: {}, detected_timezone: 'UTC', headless_locked: false,
  claude_cli: { mode: 'local', path: '/x', used_today: used, daily_limit: limit, bridge_token_set: false, resets_at: '2030-01-02T00:00' },
})
const setup = () => render(<MemoryRouter><ClaudeUsage /></MemoryRouter>)
afterEach(() => vi.restoreAllMocks())

describe('ClaudeUsage', () => {
  it('shows "Claude calls today: 143 / 250" when Claude is the AI', async () => {
    vi.spyOn(api, 'settings').mockResolvedValue(mk('claude_cli', 143, 250))
    setup()
    expect(await screen.findByRole('status')).toHaveTextContent('Claude calls today: 143 / 250')
  })
  it('says what happens when the limit is used up', async () => {
    vi.spyOn(api, 'settings').mockResolvedValue(mk('claude_cli', 250, 250))
    setup()
    expect(await screen.findByRole('status')).toHaveTextContent(/the limit is used: the agent now uses the next AI, or the built-in rules/)
  })
  it('is hidden when Claude is not in use', async () => {
    const spy = vi.spyOn(api, 'settings').mockResolvedValue(mk('ollama', 5, 250))
    setup()
    await vi.waitFor(() => expect(spy).toHaveBeenCalled())
    expect(screen.queryByRole('status')).toBeNull()
  })
})
