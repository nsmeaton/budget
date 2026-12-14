import { describe, it, expect } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import RecurringPage from '../RecurringPage'
import { renderWithProviders } from '@/test/test-utils'

describe('RecurringPage', () => {
  it('shows loading state initially', () => {
    renderWithProviders(<RecurringPage />)
    expect(screen.getByText('Loading recurring payments...')).toBeInTheDocument()
  })

  it('renders suggestions with confirm/dismiss and account name', async () => {
    renderWithProviders(<RecurringPage />)

    await waitFor(() => {
      expect(screen.getByText('Recurring Payments')).toBeInTheDocument()
    })
    expect(await screen.findByText('Council Tax')).toBeInTheDocument()
    expect(screen.getByText('HSBC — Current Account')).toBeInTheDocument()
    expect(screen.getByText('Confirm')).toBeInTheDocument()
    expect(screen.getByText('Dismiss')).toBeInTheDocument()
    expect(screen.getByText('Run detection')).toBeInTheDocument()
  })

  it('warns that annual payments need 12 months of history', async () => {
    renderWithProviders(<RecurringPage />)
    expect(
      await screen.findByText(/Annual payments stay invisible/)
    ).toBeInTheDocument()
  })
})
