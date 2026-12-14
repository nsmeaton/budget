import { describe, it, expect } from 'vitest'
import { screen, waitFor, fireEvent } from '@testing-library/react'
import { renderWithProviders } from '@/test/test-utils'
import { ReportFlagBadges, ReportExclusionsNote } from '../ReportFlags'
import TransactionsPage from '@/pages/TransactionsPage'

describe('ReportFlagBadges', () => {
  it('badges excluded and internal transactions', () => {
    renderWithProviders(
      <ReportFlagBadges tx={{ excluded_from_reports: true, internal_transfer: true, transfer_source: 'auto_pair' }} />,
    )
    expect(screen.getByText('Excluded')).toBeInTheDocument()
    expect(screen.getByText('Internal transfer')).toBeInTheDocument()
  })

  it('renders nothing for reportable transactions', () => {
    const { container } = renderWithProviders(
      <ReportFlagBadges tx={{ excluded_from_reports: false, internal_transfer: false, transfer_source: null }} />,
    )
    expect(container.textContent).toBe('')
  })
})

describe('ReportExclusionsNote', () => {
  it('states what reports left out', () => {
    renderWithProviders(<ReportExclusionsNote excludedCount={1} internalTransferCount={2} />)
    expect(screen.getByText(/1 transaction excluded from reports · 2 internal transfers ignored/)).toBeInTheDocument()
  })

  it('renders nothing when nothing is left out', () => {
    const { container } = renderWithProviders(
      <ReportExclusionsNote excludedCount={0} internalTransferCount={0} />,
    )
    expect(container.textContent).toBe('')
  })
})

describe('TransactionsPage internal transfers review', () => {
  it('opens the review list with matched pairs', async () => {
    renderWithProviders(<TransactionsPage />)
    await waitFor(() => {
      expect(screen.getByText('Tesco Groceries')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /internal transfers/i }))
    await waitFor(() => {
      expect(screen.getByText(/1 matched pair/)).toBeInTheDocument()
    })
    expect(screen.getByText(/TRANSFER TO MONZO/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /not internal/i })).toBeInTheDocument()
  })
})
