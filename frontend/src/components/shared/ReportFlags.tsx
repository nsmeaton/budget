import type { Transaction } from '@/types'

/** Badges for transactions left out of reports. */
export function ReportFlagBadges({ tx }: { tx: Pick<Transaction, 'excluded_from_reports' | 'internal_transfer' | 'transfer_source'> }) {
  if (!tx.excluded_from_reports && !tx.internal_transfer) return null
  return (
    <span className="inline-flex gap-1 ml-2 align-middle">
      {tx.internal_transfer && (
        <span
          className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-sky-500/15 text-sky-300 border border-sky-500/30"
          title={`Internal transfer between your own accounts — counts as null in reports${tx.transfer_source ? ` (${tx.transfer_source.replace('_', ' ')})` : ''}`}
        >
          Internal transfer
        </span>
      )}
      {tx.excluded_from_reports && (
        <span
          className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-amber-500/15 text-amber-300 border border-amber-500/30"
          title="Excluded from reports — still in the database"
        >
          Excluded
        </span>
      )}
    </span>
  )
}

/** "2 transactions excluded · 4 internal transfers ignored" — so report
 * numbers never silently lie about what's been left out. */
export function ReportExclusionsNote({
  excludedCount,
  internalTransferCount,
}: {
  excludedCount?: number
  internalTransferCount?: number
}) {
  const parts: string[] = []
  if (excludedCount) {
    parts.push(`${excludedCount} transaction${excludedCount !== 1 ? 's' : ''} excluded from reports`)
  }
  if (internalTransferCount) {
    parts.push(`${internalTransferCount} internal transfer${internalTransferCount !== 1 ? 's' : ''} ignored`)
  }
  if (parts.length === 0) return null
  return (
    <p className="text-xs text-muted-foreground" role="note">
      {parts.join(' · ')}
    </p>
  )
}
