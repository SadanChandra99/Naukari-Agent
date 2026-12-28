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
})
