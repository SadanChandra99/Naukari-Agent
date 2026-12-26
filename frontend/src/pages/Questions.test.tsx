import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { vi } from 'vitest'
import Questions from './Questions'
import { ToastProvider } from '../components/ui'
import { api } from '../lib/api'
import type { PendingQuestion } from '../lib/types'

const q = (over: Partial<PendingQuestion>): PendingQuestion => ({
  id: 1, profile: 'priya', platform: 'linkedin', job_id: 'li:1', job_title: 'Growth Manager', company: 'Acme', url: 'https://www.linkedin.com/jobs/view/1/',
  question: 'Do you hold a valid pilot license?', input_type: 'radio', options: ['Yes', 'No'], status: 'open', answer: null, created_at: '2026-12-23T10:00:00', ...over,
})
const setup = () => render(<ToastProvider><MemoryRouter><Questions /></MemoryRouter></ToastProvider>)
afterEach(() => vi.restoreAllMocks())

describe('Questions inbox', () => {
  it('shows the job, offers only the real options, and saves the answer for this job by default', async () => {
    vi.spyOn(api, 'questions').mockResolvedValue({ open: 1, questions: [q({})] })
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ requeued: true })
    setup()
    expect(await screen.findByText('Do you hold a valid pilot license?')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Growth Manager' })).toHaveAttribute('href', 'https://www.linkedin.com/jobs/view/1/')
    const save = screen.getByRole('button', { name: 'Save answer' })
    expect(save).toBeDisabled()
    await userEvent.selectOptions(screen.getByLabelText('Do you hold a valid pilot license?'), 'No')
    await userEvent.click(save)
    expect(answer).toHaveBeenCalledWith(1, 'No', 'job')
  })

  it('can remember the answer permanently', async () => {
    vi.spyOn(api, 'questions').mockResolvedValue({ open: 1, questions: [q({ question: 'Describe your leadership style', input_type: 'textarea', options: [] })] })
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ requeued: true })
    setup()
    await userEvent.type(await screen.findByLabelText('Describe your leadership style'), 'Servant leader')
    await userEvent.click(screen.getByLabelText(/always answer this exact question/i))
    await userEvent.click(screen.getByRole('button', { name: 'Save answer' }))
    expect(answer).toHaveBeenCalledWith(1, 'Servant leader', 'always')
  })

  it('can skip a job, and shows a friendly empty state', async () => {
    const list = vi.spyOn(api, 'questions').mockResolvedValue({ open: 1, questions: [q({})] })
    const skip = vi.spyOn(api, 'skipQuestion').mockResolvedValue({ skipped: true })
    setup()
    const button = await screen.findByRole('button', { name: 'Skip this job' })
    list.mockResolvedValue({ open: 0, questions: [] })  // what the server returns after the skip
    await userEvent.click(button)
    expect(skip).toHaveBeenCalledWith(1)
    expect(await screen.findByText('Nothing needs your input')).toBeInTheDocument()
  })
})
