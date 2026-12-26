import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { vi } from 'vitest'
import Visibility from './Visibility'
import { ToastProvider } from '../components/ui'
import { api } from '../lib/api'
import type { VisibilityResponse } from '../lib/types'

const resp: VisibilityResponse = {
  can_edit_skills: ['SEO', 'HubSpot'],
  plan: {
    profile: 'Priya', generated_at: '2026-12-23T08:00:00+00:00', coverage_pct: 62, llm_polished: false,
    market: { jobs_scanned: 40, keywords: ['Digital Marketing Manager'], locations: ['Mumbai'], skills: [], titles: [] },
    featured_skills: [{ skill: 'SEO', market_name: 'SEO', share: 0.8 }, { skill: 'HubSpot', market_name: 'HubSpot', share: 0.2 }],
    gaps: [{ skill: 'Google Ads', share: 0.7 }],
    key_skills: ['SEO', 'HubSpot'], headline: 'Digital Marketing Manager | 7+ Years Experience | SEO', summary: 'Marketer with 7+ years.',
    search_keywords: ['Growth Marketing Manager'], notes: [],
  },
}

const setup = () => render(<ToastProvider><MemoryRouter initialEntries={['/users/Priya/visibility']}><Routes><Route path="/users/:name/visibility" element={<Visibility />} /></Routes></MemoryRouter></ToastProvider>)
afterEach(() => vi.restoreAllMocks())

describe('Visibility', () => {
  it('shows coverage, keeps gap skills out of every choice, and saves only the ticked skills', async () => {
    vi.spyOn(api, 'visibility').mockResolvedValue(resp)
    const apply = vi.spyOn(api, 'applyVisibility').mockResolvedValue({ applied: ['headline'] })
    setup()
    expect(await screen.findByText(/cover 62% of what recruiters ask for/i)).toBeInTheDocument()
    expect(screen.getByText(/in demand, but not on your cv/i)).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: /google ads/i })).toBeNull()  // a skill the user lacks can never be selected
    await userEvent.click(screen.getByRole('checkbox', { name: /hubspot/i }))  // untick
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(apply).toHaveBeenCalledWith('Priya', expect.objectContaining({ skills: ['SEO'], keywords: ['Growth Marketing Manager'] }))
  })

  it('blocks saving a headline over 250 characters', async () => {
    vi.spyOn(api, 'visibility').mockResolvedValue(resp)
    setup()
    const box = await screen.findByLabelText(/headline/i)
    await userEvent.clear(box)
    await userEvent.type(box, 'x'.repeat(251))
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
  })

  it('starts a read-only analysis run', async () => {
    vi.spyOn(api, 'visibility').mockResolvedValue({ plan: null, can_edit_skills: [] })
    const start = vi.spyOn(api, 'startRuns').mockResolvedValue([])
    setup()
    await userEvent.click(await screen.findByRole('button', { name: /analyse the market/i }))
    expect(start).toHaveBeenCalledWith(['Priya'], 'visibility')
  })
})
