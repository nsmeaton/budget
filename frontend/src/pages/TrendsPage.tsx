import { useState, useEffect } from 'react'
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@/components/ui/table'
import AccountFilter, { accountParams } from '@/components/shared/AccountFilter'
import { ReportExclusionsNote } from '@/components/shared/ReportFlags'
import { useDateRange } from '@/contexts/DateRangeContext'
import { usePrivacy } from '@/contexts/PrivacyContext'
import { formatCurrency, maskedCurrency, monthLabel, MASKED_AMOUNT } from '@/lib/utils'
import { TIER_CHART_COLORS } from '@/components/shared/TierBadge'
import api from '@/api/client'
import type { CategoryMover, TrendsResponse } from '@/types'
import {
  LineChart, Line, AreaChart, Area, BarChart, Bar, ComposedChart,
  XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer,
} from 'recharts'

const CATEGORY_COLORS = [
  '#f87171', '#fbbf24', '#60a5fa', '#a78bfa', '#34d399',
  '#fb923c', '#38bdf8', '#f472b6',
]

function ChangeCell({ change, pct, hidden }: {
  change: number | null
  pct: number | null
  hidden: boolean
}) {
  if (change === null) return <span className="text-muted-foreground">—</span>
  const colour = change > 0 ? 'text-red-400' : change < 0 ? 'text-green-400' : 'text-muted-foreground'
  return (
    <span className={colour}>
      {hidden ? MASKED_AMOUNT : `${change > 0 ? '+' : ''}${formatCurrency(change)}`}
      {pct !== null && !hidden ? ` (${pct > 0 ? '+' : ''}${pct.toFixed(1)}%)` : ''}
    </span>
  )
}

function MoversList({ title, movers, hidden }: {
  title: string
  movers: CategoryMover[]
  hidden: boolean
}) {
  return (
    <Card className="bg-[#1a1a1a] border-border/50">
      <CardHeader><CardTitle className="text-sm font-medium">{title}</CardTitle></CardHeader>
      <CardContent>
        {movers.length === 0 ? (
          <p className="text-sm text-muted-foreground">Not enough history yet.</p>
        ) : (
          <div className="space-y-2">
            {movers.slice(0, 5).map(m => (
              <div key={m.category_name} className="flex items-center justify-between text-sm">
                <span>{m.category_name}</span>
                <ChangeCell change={m.change} pct={m.change_pct} hidden={hidden} />
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  )
}

export default function TrendsPage() {
  const { dateParams } = useDateRange()
  const { hideAmounts } = usePrivacy()
  const [data, setData] = useState<TrendsResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [accountFilter, setAccountFilter] = useState('all')
  const [selectedCategory, setSelectedCategory] = useState<string>('')

  const fc = (amount: number) => maskedCurrency(amount, hideAmounts)
  const tooltipFormatter = (value: any) => hideAmounts ? MASKED_AMOUNT : formatCurrency(Number(value))

  useEffect(() => {
    setLoading(true)
    api.get('/trends', { params: { ...dateParams, ...accountParams(accountFilter) } })
      .then(r => {
        setData(r.data)
        if (r.data.category_trends.length > 0) {
          setSelectedCategory(prev =>
            r.data.category_trends.some((c: any) => c.category_name === prev)
              ? prev
              : r.data.category_trends[0].category_name)
        }
      })
      .catch(console.error)
      .finally(() => setLoading(false))
  }, [dateParams.date_from, dateParams.date_to, accountFilter])

  if (loading && !data) return <div className="text-muted-foreground">Loading trends...</div>
  if (!data) return <div className="text-muted-foreground">No data available</div>

  const sortedMonths = data.months.length > 0
    ? data.months
    : Array.from(new Set(data.category_trends.flatMap(ct => ct.data.map(d => d.month)))).sort()

  // Chart the biggest categories; the table below covers every category.
  const chartCategories = data.category_trends.slice(0, 8)
  const categoryLineData = sortedMonths.map(month => {
    const point: any = { month: monthLabel(month) }
    chartCategories.forEach(ct => {
      point[ct.category_name] = ct.data.find(d => d.month === month)?.amount || 0
    })
    return point
  })

  const tierAreaData = sortedMonths.map(month => {
    const point: any = { month: monthLabel(month) }
    data.tier_trends.forEach(tt => {
      point[tt.tier] = tt.data.find(d => d.month === month)?.amount || 0
    })
    return point
  })

  const incVsSpend = data.income_vs_spending.map(d => ({
    month: monthLabel(d.month),
    Income: d.income,
    Spending: d.spending,
    Savings: d.savings,
  }))

  const selected = data.category_trends.find(c => c.category_name === selectedCategory)
  const selectedData = (selected?.data || []).map(d => ({
    month: monthLabel(d.month),
    Recurring: d.recurring,
    'One-off': d.one_off,
    '3-month average': d.rolling_3,
    '12-month average': d.rolling_12,
  }))

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between flex-wrap gap-3">
        <h1 className="text-2xl font-bold">Trends</h1>
        <AccountFilter value={accountFilter} onChange={setAccountFilter} />
      </div>
      <ReportExclusionsNote excludedCount={data?.excluded_count} internalTransferCount={data?.internal_transfer_count} />

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {/* Category Spending Trends (largest categories) */}
        <Card className="bg-[#1a1a1a] border-border/50">
          <CardHeader>
            <CardTitle className="text-sm font-medium">Category Spending Trends</CardTitle>
          </CardHeader>
          <CardContent>
            <ResponsiveContainer width="100%" height={300}>
              <LineChart data={categoryLineData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#333" />
                <XAxis dataKey="month" tick={{ fill: '#888', fontSize: 12 }} />
                <YAxis tick={{ fill: '#888', fontSize: 12 }} tickFormatter={v => hideAmounts ? '•••' : v} />
                <Tooltip
                  contentStyle={{ backgroundColor: '#1e1e2e', border: '1px solid #333', borderRadius: 8 }}
                  labelStyle={{ color: '#ccc' }}
                  formatter={tooltipFormatter}
                />
                <Legend />
                {chartCategories.map((ct, i) => (
                  <Line
                    key={ct.category_name}
                    type="monotone"
                    dataKey={ct.category_name}
                    stroke={CATEGORY_COLORS[i % CATEGORY_COLORS.length]}
                    strokeWidth={2}
                    dot={{ r: 3 }}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>

        {/* Tier Breakdown Over Time */}
        <Card className="bg-[#1a1a1a] border-border/50">
          <CardHeader>
            <CardTitle className="text-sm font-medium">Tier Breakdown Over Time</CardTitle>
          </CardHeader>
          <CardContent>
            <ResponsiveContainer width="100%" height={300}>
              <AreaChart data={tierAreaData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#333" />
                <XAxis dataKey="month" tick={{ fill: '#888', fontSize: 12 }} />
                <YAxis tick={{ fill: '#888', fontSize: 12 }} tickFormatter={v => hideAmounts ? '•••' : v} />
                <Tooltip
                  contentStyle={{ backgroundColor: '#1e1e2e', border: '1px solid #333', borderRadius: 8 }}
                  labelStyle={{ color: '#ccc' }}
                  formatter={tooltipFormatter}
                />
                <Legend />
                <Area type="monotone" dataKey="Essential" stackId="1" fill={TIER_CHART_COLORS.Essential} stroke={TIER_CHART_COLORS.Essential} fillOpacity={0.6} />
                <Area type="monotone" dataKey="Optional" stackId="1" fill={TIER_CHART_COLORS.Optional} stroke={TIER_CHART_COLORS.Optional} fillOpacity={0.6} />
                <Area type="monotone" dataKey="Discretionary" stackId="1" fill={TIER_CHART_COLORS.Discretionary} stroke={TIER_CHART_COLORS.Discretionary} fillOpacity={0.6} />
              </AreaChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
      </div>

      {/* Per-category detail: recurring vs one-off + rolling averages */}
      <Card className="bg-[#1a1a1a] border-border/50">
        <CardHeader>
          <div className="flex items-center justify-between flex-wrap gap-3">
            <CardTitle className="text-sm font-medium">
              Category Detail — recurring vs one-off
            </CardTitle>
            <Select value={selectedCategory} onValueChange={setSelectedCategory}>
              <SelectTrigger className="w-[200px]" aria-label="Choose category">
                <SelectValue placeholder="Category" />
              </SelectTrigger>
              <SelectContent>
                {data.category_trends.map(ct => (
                  <SelectItem key={ct.category_name} value={ct.category_name}>
                    {ct.category_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </CardHeader>
        <CardContent>
          <ResponsiveContainer width="100%" height={300}>
            <ComposedChart data={selectedData}>
              <CartesianGrid strokeDasharray="3 3" stroke="#333" />
              <XAxis dataKey="month" tick={{ fill: '#888', fontSize: 12 }} />
              <YAxis tick={{ fill: '#888', fontSize: 12 }} tickFormatter={v => hideAmounts ? '•••' : v} />
              <Tooltip
                contentStyle={{ backgroundColor: '#1e1e2e', border: '1px solid #333', borderRadius: 8 }}
                labelStyle={{ color: '#ccc' }}
                formatter={tooltipFormatter}
              />
              <Legend />
              <Bar dataKey="Recurring" stackId="1" fill="#60a5fa" />
              <Bar dataKey="One-off" stackId="1" fill="#f87171" radius={[2, 2, 0, 0]} />
              <Line type="monotone" dataKey="3-month average" stroke="#fbbf24" strokeWidth={2} dot={false} />
              <Line type="monotone" dataKey="12-month average" stroke="#a78bfa" strokeWidth={2} dot={false} />
            </ComposedChart>
          </ResponsiveContainer>
          <p className="text-xs text-muted-foreground mt-2">
            Recurring split counts confirmed recurring payments only — confirm
            suggestions on the Recurring page to build this up.
          </p>
        </CardContent>
      </Card>

      {/* Movers */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <MoversList title="Biggest movers — month on month" movers={data.mom_movers} hidden={hideAmounts} />
        <MoversList title="Biggest movers — year on year" movers={data.yoy_movers} hidden={hideAmounts} />
      </div>

      {/* Every category */}
      <Card className="bg-[#1a1a1a] border-border/50">
        <CardHeader>
          <CardTitle className="text-sm font-medium">All Categories</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Category</TableHead>
                <TableHead className="text-right">Total</TableHead>
                <TableHead className="text-right">Avg / month</TableHead>
                <TableHead className="text-right">Recurring</TableHead>
                <TableHead className="text-right">One-off</TableHead>
                <TableHead className="text-right">Month on month</TableHead>
                <TableHead className="text-right">Year on year</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.category_trends.map(ct => (
                <TableRow key={`${ct.category_id ?? 'none'}-${ct.category_name}`}>
                  <TableCell>
                    <button
                      className="font-medium hover:underline"
                      onClick={() => setSelectedCategory(ct.category_name)}
                    >
                      {ct.category_name}
                    </button>
                    {ct.group_name && (
                      <div className="text-xs text-muted-foreground">{ct.group_name}</div>
                    )}
                  </TableCell>
                  <TableCell className="text-right">{fc(ct.total)}</TableCell>
                  <TableCell className="text-right">{fc(ct.avg_monthly)}</TableCell>
                  <TableCell className="text-right">{fc(ct.recurring_total)}</TableCell>
                  <TableCell className="text-right">{fc(ct.one_off_total)}</TableCell>
                  <TableCell className="text-right">
                    <ChangeCell change={ct.mom_change} pct={ct.mom_change_pct} hidden={hideAmounts} />
                  </TableCell>
                  <TableCell className="text-right">
                    <ChangeCell change={ct.yoy_change} pct={ct.yoy_change_pct} hidden={hideAmounts} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {/* Income vs Spending */}
      <Card className="bg-[#1a1a1a] border-border/50">
        <CardHeader>
          <CardTitle className="text-sm font-medium">Income vs Total Spending</CardTitle>
        </CardHeader>
        <CardContent>
          <ResponsiveContainer width="100%" height={300}>
            <BarChart data={incVsSpend}>
              <CartesianGrid strokeDasharray="3 3" stroke="#333" />
              <XAxis dataKey="month" tick={{ fill: '#888', fontSize: 12 }} />
              <YAxis tick={{ fill: '#888', fontSize: 12 }} tickFormatter={v => hideAmounts ? '•••' : v} />
              <Tooltip
                contentStyle={{ backgroundColor: '#1e1e2e', border: '1px solid #333', borderRadius: 8 }}
                labelStyle={{ color: '#ccc' }}
                formatter={tooltipFormatter}
              />
              <Legend />
              <Bar dataKey="Income" fill="#4ade80" radius={[2, 2, 0, 0]} />
              <Bar dataKey="Spending" fill="#f87171" radius={[2, 2, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </CardContent>
      </Card>

      {/* Top Spending Categories */}
      <Card className="bg-[#1a1a1a] border-border/50">
        <CardHeader>
          <CardTitle className="text-sm font-medium">Top Spending Categories</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="space-y-3">
            {data.top_categories.map((cat, i) => (
              <div key={cat.category_name} className="flex items-center gap-3">
                <span className="text-xs text-muted-foreground w-5">{i + 1}</span>
                <div className="flex-1">
                  <div className="flex items-center justify-between mb-1">
                    <span className="text-sm font-medium">{cat.category_name}</span>
                    <span className="text-sm text-muted-foreground">{fc(cat.total)}</span>
                  </div>
                  <div className="h-2 bg-[#222] rounded-full overflow-hidden">
                    <div
                      className="h-full rounded-full"
                      style={{
                        width: `${cat.percentage}%`,
                        backgroundColor: CATEGORY_COLORS[i % CATEGORY_COLORS.length],
                      }}
                    />
                  </div>
                </div>
                <span className="text-xs text-muted-foreground w-12 text-right">
                  {cat.percentage.toFixed(1)}%
                </span>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
