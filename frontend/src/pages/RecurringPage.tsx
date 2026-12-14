import { useState, useEffect, useCallback, Fragment } from 'react'
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@/components/ui/table'
import AccountFilter, { accountParams } from '@/components/shared/AccountFilter'
import { usePrivacy } from '@/contexts/PrivacyContext'
import { maskedCurrency, formatDate } from '@/lib/utils'
import api from '@/api/client'
import type { RecurringListResponse, RecurringPayment, RecurringStatus } from '@/types'
import { Check, X, RefreshCw, ChevronDown, ChevronRight, AlertTriangle, TrendingUp } from 'lucide-react'

const CADENCE_LABELS: Record<string, string> = {
  weekly: 'Weekly',
  fortnightly: 'Fortnightly',
  four_weekly: 'Every 4 weeks',
  monthly: 'Monthly',
  quarterly: 'Quarterly',
  annual: 'Annual',
}

const PAYMENT_TYPE_LABELS: Record<string, string> = {
  direct_debit: 'Direct debit',
  standing_order: 'Standing order',
  card: 'Card',
  other: 'Recurring',
}

const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

function ordinal(day: number): string {
  const suffix = day % 10 === 1 && day !== 11 ? 'st'
    : day % 10 === 2 && day !== 12 ? 'nd'
    : day % 10 === 3 && day !== 13 ? 'rd' : 'th'
  return `${day}${suffix}`
}

function typicalWhen(rp: RecurringPayment): string {
  if (rp.typical_day) return `around the ${ordinal(rp.typical_day)}`
  if (rp.typical_weekday !== null && rp.typical_weekday !== undefined) {
    return `on ${WEEKDAYS[rp.typical_weekday]}s`
  }
  return ''
}

export default function RecurringPage() {
  const { hideAmounts } = usePrivacy()
  const [data, setData] = useState<RecurringListResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [detecting, setDetecting] = useState(false)
  const [accountFilter, setAccountFilter] = useState('all')
  const [statusFilter, setStatusFilter] = useState<'all' | RecurringStatus>('all')
  const [includeTransfers, setIncludeTransfers] = useState(false)
  const [includeIncome, setIncludeIncome] = useState(false)
  const [expanded, setExpanded] = useState<number | null>(null)
  const [renameDraft, setRenameDraft] = useState('')
  const [createRule, setCreateRule] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  const fc = (amount: number) => maskedCurrency(amount, hideAmounts)

  const load = useCallback(() => {
    setLoading(true)
    api.get('/recurring', { params: accountParams(accountFilter) })
      .then(r => setData(r.data))
      .catch(console.error)
      .finally(() => setLoading(false))
  }, [accountFilter])

  useEffect(() => { load() }, [load])

  const runDetect = async () => {
    setDetecting(true)
    setMessage(null)
    try {
      const r = await api.post('/recurring/detect', {
        ...accountParams(accountFilter),
        include_transfers: includeTransfers,
        include_income: includeIncome,
      })
      setData({ items: r.data.items, summary: r.data.summary })
      setMessage(
        r.data.new_suggestions > 0
          ? `${r.data.new_suggestions} new suggestion${r.data.new_suggestions === 1 ? '' : 's'} to review.`
          : 'Detection complete — no new suggestions.'
      )
    } catch (e) {
      console.error(e)
      setMessage('Detection failed — check the backend logs.')
    } finally {
      setDetecting(false)
    }
  }

  const patch = async (id: number, body: Record<string, unknown>) => {
    try {
      await api.patch(`/recurring/${id}`, body)
      load()
    } catch (e) {
      console.error(e)
    }
  }

  if (loading && !data) return <div className="text-muted-foreground">Loading recurring payments...</div>
  if (!data) return <div className="text-muted-foreground">No data available</div>

  const { items, summary } = data
  const visible = statusFilter === 'all' ? items : items.filter(i => i.status === statusFilter)

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between flex-wrap gap-3">
        <h1 className="text-2xl font-bold">Recurring Payments</h1>
        <div className="flex items-center gap-3 flex-wrap">
          <AccountFilter value={accountFilter} onChange={setAccountFilter} />
          <Button onClick={runDetect} disabled={detecting}>
            <RefreshCw className={`h-4 w-4 mr-2 ${detecting ? 'animate-spin' : ''}`} />
            {detecting ? 'Detecting...' : 'Run detection'}
          </Button>
        </div>
      </div>

      <div className="flex items-center gap-6 text-sm text-muted-foreground flex-wrap">
        <label className="flex items-center gap-2 cursor-pointer">
          <Checkbox checked={includeTransfers} onCheckedChange={v => setIncludeTransfers(!!v)} />
          Include internal transfers
        </label>
        <label className="flex items-center gap-2 cursor-pointer">
          <Checkbox checked={includeIncome} onCheckedChange={v => setIncludeIncome(!!v)} />
          Include income
        </label>
        {message && <span>{message}</span>}
      </div>

      {/* Summary */}
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <Card className="bg-[#1a1a1a] border-border/50">
          <CardHeader><CardTitle className="text-sm font-medium">Committed monthly</CardTitle></CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{fc(summary.confirmed_monthly_total)}</div>
            <p className="text-xs text-muted-foreground">confirmed recurring outgoings</p>
          </CardContent>
        </Card>
        <Card className="bg-[#1a1a1a] border-border/50">
          <CardHeader><CardTitle className="text-sm font-medium">Committed annually</CardTitle></CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{fc(summary.confirmed_annualised_total)}</div>
            <p className="text-xs text-muted-foreground">{summary.confirmed_count} confirmed</p>
          </CardContent>
        </Card>
        <Card className="bg-[#1a1a1a] border-border/50">
          <CardHeader><CardTitle className="text-sm font-medium">Awaiting review</CardTitle></CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{summary.suggested_count}</div>
            <p className="text-xs text-muted-foreground">suggestions to confirm or dismiss</p>
          </CardContent>
        </Card>
        <Card className="bg-[#1a1a1a] border-border/50">
          <CardHeader><CardTitle className="text-sm font-medium">History covered</CardTitle></CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{summary.months_of_data} months</div>
            <p className="text-xs text-muted-foreground">
              {summary.months_of_data < 12
                ? 'Annual payments stay invisible until a 12-month import exists.'
                : 'Enough history to spot annual payments.'}
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Status filter */}
      <div className="flex gap-2 flex-wrap">
        {(['all', 'suggested', 'confirmed', 'dismissed', 'ended'] as const).map(s => (
          <Button
            key={s}
            size="sm"
            variant={statusFilter === s ? 'default' : 'outline'}
            onClick={() => setStatusFilter(s)}
          >
            {s === 'all' ? 'All' : s[0].toUpperCase() + s.slice(1)}
          </Button>
        ))}
      </div>

      <Card className="bg-[#1a1a1a] border-border/50">
        <CardContent className="p-0">
          {visible.length === 0 ? (
            <p className="p-6 text-sm text-muted-foreground">
              Nothing here yet. Run detection to scan your transactions for
              direct debits, subscriptions and other recurring payments.
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-8" />
                  <TableHead>Payee</TableHead>
                  <TableHead>Account</TableHead>
                  <TableHead>Cadence</TableHead>
                  <TableHead className="text-right">Typical amount</TableHead>
                  <TableHead className="text-right">Per year</TableHead>
                  <TableHead>Next expected</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {visible.map(rp => (
                  <Fragment key={rp.id}>
                    <TableRow>
                      <TableCell>
                        <button
                          aria-label={`Show occurrences for ${rp.display_name}`}
                          onClick={() => {
                            setExpanded(expanded === rp.id ? null : rp.id)
                            setRenameDraft(rp.display_name)
                            setCreateRule(false)
                          }}
                          className="text-muted-foreground hover:text-foreground"
                        >
                          {expanded === rp.id
                            ? <ChevronDown className="h-4 w-4" />
                            : <ChevronRight className="h-4 w-4" />}
                        </button>
                      </TableCell>
                      <TableCell>
                        <div className="font-medium">{rp.display_name}</div>
                        <div className="text-xs text-muted-foreground">
                          {PAYMENT_TYPE_LABELS[rp.payment_type] || 'Recurring'}
                          {rp.category_name
                            ? ` · ${rp.category_name}`
                            : rp.suggested_category
                              ? ` · suggested: ${rp.suggested_category}`
                              : ''}
                          {rp.merchant_name ? ` · recognised merchant` : ''}
                          {rp.provisional ? ' · provisional (seen twice)' : ''}
                        </div>
                        {rp.price_rise && (
                          <div className="text-xs text-amber-400 flex items-center gap-1 mt-0.5">
                            <TrendingUp className="h-3 w-3" />
                            Latest payment rose to {fc(rp.amount_latest)}
                          </div>
                        )}
                        {rp.missed && (
                          <div className="text-xs text-red-400 flex items-center gap-1 mt-0.5">
                            <AlertTriangle className="h-3 w-3" />
                            Expected {rp.next_expected ? formatDate(rp.next_expected) : ''} — not seen yet
                          </div>
                        )}
                      </TableCell>
                      <TableCell className="text-sm text-muted-foreground">
                        {rp.bank_name} — {rp.account_name}
                      </TableCell>
                      <TableCell className="text-sm">
                        {CADENCE_LABELS[rp.cadence] || rp.cadence}
                        <div className="text-xs text-muted-foreground">{typicalWhen(rp)}</div>
                      </TableCell>
                      <TableCell className="text-right">
                        {fc(rp.amount_median)}
                        {rp.amount_behaviour === 'variable' && (
                          <div className="text-xs text-muted-foreground">
                            {fc(rp.amount_min)}–{fc(rp.amount_max)}
                          </div>
                        )}
                      </TableCell>
                      <TableCell className="text-right">{fc(rp.annualised_cost)}</TableCell>
                      <TableCell className="text-sm text-muted-foreground">
                        {rp.next_expected ? formatDate(rp.next_expected) : '—'}
                      </TableCell>
                      <TableCell>
                        <Badge variant={rp.status === 'confirmed' ? 'default' : 'secondary'}>
                          {rp.status}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-right">
                        {rp.status === 'suggested' && (
                          <div className="flex gap-1 justify-end">
                            <Button size="sm" onClick={() => patch(rp.id, { status: 'confirmed' })}>
                              <Check className="h-3.5 w-3.5 mr-1" /> Confirm
                            </Button>
                            <Button size="sm" variant="outline"
                              onClick={() => patch(rp.id, { status: 'dismissed' })}>
                              <X className="h-3.5 w-3.5 mr-1" /> Dismiss
                            </Button>
                          </div>
                        )}
                        {rp.status === 'confirmed' && (
                          <Button size="sm" variant="outline"
                            onClick={() => patch(rp.id, { status: 'ended' })}>
                            Mark ended
                          </Button>
                        )}
                        {(rp.status === 'dismissed' || rp.status === 'ended') && (
                          <Button size="sm" variant="outline"
                            onClick={() => patch(rp.id, { status: 'suggested' })}>
                            Restore
                          </Button>
                        )}
                      </TableCell>
                    </TableRow>
                    {expanded === rp.id && (
                      <TableRow key={`${rp.id}-detail`}>
                        <TableCell colSpan={9} className="bg-[#161616]">
                          <div className="space-y-3 py-2">
                            <div className="flex items-center gap-2 flex-wrap">
                              <Input
                                value={renameDraft}
                                onChange={e => setRenameDraft(e.target.value)}
                                className="w-[240px]"
                                aria-label="Display name"
                              />
                              <Button size="sm" variant="outline"
                                onClick={() => patch(rp.id, { display_name: renameDraft })}>
                                Rename
                              </Button>
                              {rp.status === 'suggested' && rp.category_id && (
                                <label className="flex items-center gap-2 text-sm text-muted-foreground cursor-pointer">
                                  <Checkbox checked={createRule}
                                    onCheckedChange={v => setCreateRule(!!v)} />
                                  Also create a categorisation rule on confirm
                                </label>
                              )}
                              {rp.status === 'suggested' && (
                                <Button size="sm"
                                  onClick={() => patch(rp.id, { status: 'confirmed', create_rule: createRule })}>
                                  <Check className="h-3.5 w-3.5 mr-1" /> Confirm
                                </Button>
                              )}
                            </div>
                            <div className="text-xs text-muted-foreground">
                              Seen {rp.occurrence_count} times
                              {rp.first_seen ? ` since ${formatDate(rp.first_seen)}` : ''}
                              {rp.last_seen ? `, last ${formatDate(rp.last_seen)}` : ''}
                              {` · confidence ${Math.round(rp.confidence * 100)}%`}
                              {` · ${rp.amount_behaviour.replace('_', ' ')} amount`}
                              {rp.merchant_name ? ` · merchant: ${rp.merchant_name}` : ''}
                            </div>
                            {rp.aliases.length > 0 && (
                              <div className="text-xs text-muted-foreground">
                                Also matches: {rp.aliases.join(', ')} — your
                                confirm/dismiss decision applies to these
                                variants too.
                              </div>
                            )}
                            {(rp.status !== 'suggested' || rp.user_edited || rp.aliases.length > 0) && (
                              <div>
                                <Button size="sm" variant="outline"
                                  onClick={() => patch(rp.id, { reset_learned: true })}>
                                  Reset learned decision
                                </Button>
                                <span className="text-xs text-muted-foreground ml-2">
                                  Back to a fresh suggestion; variant aliases forgotten.
                                </span>
                              </div>
                            )}
                            <ul className="text-sm space-y-1">
                              {rp.occurrences.map(o => (
                                <li key={o.transaction_id} className={`flex gap-4 ${(o.excluded_from_reports || o.internal_transfer) ? 'opacity-60' : ''}`}>
                                  <span className="text-muted-foreground w-28">{formatDate(o.date)}</span>
                                  <span className="flex-1">
                                    {o.description}
                                    {o.excluded_from_reports && <span className="ml-2 px-1.5 py-0.5 rounded text-[10px] font-medium bg-amber-500/15 text-amber-300 border border-amber-500/30">Excluded</span>}
                                    {o.internal_transfer && <span className="ml-2 px-1.5 py-0.5 rounded text-[10px] font-medium bg-sky-500/15 text-sky-300 border border-sky-500/30">Internal transfer</span>}
                                  </span>
                                  <span>{fc(Math.abs(o.amount))}</span>
                                </li>
                              ))}
                            </ul>
                          </div>
                        </TableCell>
                      </TableRow>
                    )}
                  </Fragment>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
