import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { vi } from 'vitest'
import Settings from './Settings'
import { ToastProvider } from '../components/ui'
import { api } from '../lib/api'
import type { MachineSettings } from '../lib/types'

const base: MachineSettings = {
  values: { 'llm.provider': 'ollama', 'llm.ollama.base_url': 'http://localhost:11434', 'llm.ollama.model': 'llama3.1:8b', 'llm.groq.model': 'm', 'llm.gemini.model': 'g',
            'llm.openai_compat.base_url': '', 'llm.openai_compat.model': '', 'browser.headless': false, 'schedule.timezone': 'Europe/London' },
  saved: [], secrets: { GROQ_API_KEY: false, GEMINI_API_KEY: false, OPENAI_COMPAT_API_KEY: false }, detected_timezone: 'Europe/London', headless_locked: false,
}
const setup = () => render(<ToastProvider><MemoryRouter><Settings /></MemoryRouter></ToastProvider>)
afterEach(() => vi.restoreAllMocks())

describe('Settings', () => {
  it('saves only what changed, and sends an API key only when one is typed', async () => {
    vi.spyOn(api, 'settings').mockResolvedValue(base)
    const save = vi.spyOn(api, 'saveSettings').mockResolvedValue(base)
    setup()
    await userEvent.selectOptions(await screen.findByLabelText(/^provider/i), 'groq')
    await userEvent.type(screen.getByLabelText(/groq api key/i), 'gsk-1')
    await userEvent.click(screen.getByRole('button', { name: /save settings/i }))
    expect(save).toHaveBeenCalledWith({ 'llm.provider': 'groq' }, { GROQ_API_KEY: 'gsk-1' })
  })

  it('never shows a saved key, only that one is saved', async () => {
    vi.spyOn(api, 'settings').mockResolvedValue({ ...base, values: { ...base.values, 'llm.provider': 'gemini' }, secrets: { ...base.secrets, GEMINI_API_KEY: true } })
    setup()
    expect(await screen.findByText('(saved)')).toBeInTheDocument()
    expect(screen.getByLabelText(/gemini api key/i)).toHaveValue('')
  })

  it('Claude CLI: shows today\'s usage and saves a new daily limit', async () => {
    const claude = { mode: 'local' as const, path: '/usr/local/bin/claude', used_today: 143, daily_limit: 250, bridge_token_set: false,
                     agent_used_today: 40, agent_limit: 150, resets_at: '2030-01-02T00:00' }
    const cur = { ...base, claude_cli: claude, values: { ...base.values, 'llm.provider': 'claude_cli', 'llm.claude_cli.daily_limit': 250, 'llm.claude_cli.agent_share': 60, 'llm.claude_cli.max_parallel': 2,
                  'llm.claude_cli.command': 'claude', 'llm.claude_cli.model': '', 'llm.claude_cli.bridge_url': '' }, secrets: { ...base.secrets, CLAUDE_BRIDGE_TOKEN: false } }
    vi.spyOn(api, 'settings').mockResolvedValue(cur)
    const save = vi.spyOn(api, 'saveSettings').mockResolvedValue(cur)
    setup()
    expect(await screen.findByText(/claude calls today/i)).toHaveTextContent('Claude calls today: 143 / 250')
    expect(screen.getByText(/claude calls today/i)).toHaveTextContent('used 40 of its 150')
    const box = screen.getByLabelText(/daily limit/i)
    await userEvent.clear(box)
    await userEvent.type(box, '50')
    await userEvent.click(screen.getByRole('button', { name: /save settings/i }))
    expect(save).toHaveBeenCalledWith({ 'llm.claude_cli.daily_limit': 50 }, {})
  })

  it('lists OpenAI and Anthropic, warns that hosted AIs get CV text, and saves the agent share', async () => {
    const cur = { ...base, values: { ...base.values, 'llm.provider': 'openai', 'llm.openai.model': 'gpt-4o-mini' } }
    vi.spyOn(api, 'settings').mockResolvedValue(cur)
    const save = vi.spyOn(api, 'saveSettings').mockResolvedValue(cur)
    setup()
    const sel = await screen.findByLabelText(/^provider/i)
    expect(sel).toHaveTextContent(/OpenAI \(needs an API key\)/)
    expect(sel).toHaveTextContent(/Anthropic API/)
    expect(screen.getByText(/CV and job text are sent to this hosted AI/i)).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText(/openai api key/i), 'sk-1')
    await userEvent.click(screen.getByRole('button', { name: /save settings/i }))
    expect(save).toHaveBeenCalledWith({}, { OPENAI_API_KEY: 'sk-1' })
  })

  it('Test AI shows how many Claude calls are used afterwards', async () => {
    const claude = { mode: 'local' as const, path: '/x', used_today: 7, daily_limit: 250, bridge_token_set: false }
    const cur = { ...base, claude_cli: claude, values: { ...base.values, 'llm.provider': 'claude_cli', 'llm.claude_cli.daily_limit': 250, 'llm.claude_cli.max_parallel': 2 } }
    vi.spyOn(api, 'settings').mockResolvedValue(cur)
    vi.spyOn(api, 'testLlm').mockResolvedValue({ ok: true, provider: 'claude_cli', reply: 'OK', claude_cli: claude })
    setup()
    await userEvent.click(await screen.findByRole('button', { name: /test the saved ai settings/i }))
    expect(await screen.findByText(/Claude calls today: 7 \/ 250/)).toBeInTheDocument()
  })
})
