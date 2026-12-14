// ── Types matching backend schemas ──

export interface Account {
  id: number
  bank_name: string
  account_name: string
  created_at: string
  bank_profile: BankProfile | null
  transaction_count: number
  last_import_date: string | null
  current_balance: number | null
}

export interface BankProfile {
  id: number
  account_id: number
  date_column: number
  description_column: number
  amount_column: number | null
  debit_column: number | null
  credit_column: number | null
  balance_column: number | null
  date_format: string
  has_header: boolean
}

export interface CategoryGroup {
  id: number
  name: string
  categories: Category[]
  transaction_count: number
  total_spend: number
}

export interface Category {
  id: number
  group_id: number
  group_name: string
  name: string
  default_tier: string | null
  transaction_count: number
  total_spend: number
  created_at: string
}

export interface Rule {
  id: number
  match_pattern: string
  match_type: string
  category_id: number
  category_name: string
  default_tier: string | null
  matched_count: number
  created_at: string
}

export interface Transaction {
  id: number
  account_id: number
  account_name: string
  bank_name: string
  parent_id: number | null
  date: string
  description: string
  amount: number
  balance: number | null
  direction: string
  flow_type: string | null
  income_type: string | null
  tier: string | null
  category_id: number | null
  category_name: string
  item: string | null
  is_split: boolean
  rule_id: number | null
  excluded_from_reports: boolean
  internal_transfer: boolean
  transfer_counterpart_id: number | null
  transfer_source: string | null
  transfer_override: string | null
  recurring_payment_id?: number | null
  children: Transaction[]
  created_at: string
  updated_at: string
}

export interface TransactionListResponse {
  items: Transaction[]
  total: number
  page: number
  page_size: number
}

export interface MonthlyBreakdown {
  month: string
  income_salary: number
  income_bonus: number
  income_rsu: number
  income_investments: number
  income_total: number
  spending_essential: number
  spending_optional: number
  spending_discretionary: number
  spending_total: number
  savings: number
  transfers: number
  net: number
}

export interface DashboardKPIs {
  total_income: number
  total_spending: number
  avg_monthly_essential: number
  avg_monthly_essential_optional: number
  total_savings: number
  savings_rate: number
  income_change_pct: number | null
}

export interface DashboardResponse {
  kpis: DashboardKPIs
  monthly_breakdown: MonthlyBreakdown[]
  date_from: string
  date_to: string
  excluded_count: number
  internal_transfer_count: number
}

export interface CategoryTrendPoint {
  month: string
  amount: number
  rolling_3: number | null
  rolling_12: number | null
  recurring: number
  one_off: number
}

export interface CategoryTrend {
  category_name: string
  category_id: number | null
  group_name: string
  total: number
  avg_monthly: number
  mom_change: number | null
  mom_change_pct: number | null
  yoy_change: number | null
  yoy_change_pct: number | null
  recurring_total: number
  one_off_total: number
  data: CategoryTrendPoint[]
}

export interface CategoryMover {
  category_name: string
  change: number
  change_pct: number | null
  latest_month_amount: number
  previous_amount: number
}

export interface TierTrend {
  tier: string
  data: { month: string; amount: number }[]
}

export interface TopCategory {
  category_name: string
  total: number
  percentage: number
}

export interface TrendsResponse {
  category_trends: CategoryTrend[]
  tier_trends: TierTrend[]
  income_vs_spending: { month: string; income: number; spending: number; savings: number }[]
  top_categories: TopCategory[]
  months: string[]
  mom_movers: CategoryMover[]
  yoy_movers: CategoryMover[]
  account_id: number | null
  excluded_count: number
  internal_transfer_count: number
}

// ── Recurring payments ──
export type RecurringStatus = 'suggested' | 'confirmed' | 'dismissed' | 'ended'
export type RecurringCadence =
  | 'weekly' | 'fortnightly' | 'four_weekly' | 'monthly' | 'quarterly' | 'annual'

export interface RecurringOccurrence {
  transaction_id: number
  date: string
  description: string
  amount: number
  excluded_from_reports: boolean
  internal_transfer: boolean
}

// ── Internal transfers ──
export interface TransferLeg {
  transaction_id: number
  date: string
  description: string
  amount: number
  account_id: number
  account_name: string
  bank_name: string
}

export interface TransferReviewItem {
  id: number
  amount: number
  source: string | null
  out_transaction: TransferLeg | null
  in_transaction: TransferLeg | null
}

export interface TransferListResponse {
  items: TransferReviewItem[]
  summary: {
    pair_count: number
    one_sided_count: number
    manual_count: number
    total_marked: number
  }
}

export interface TransferDetectResponse extends TransferListResponse {
  pairs_detected: number
  one_sided_detected: number
  window_days: number
}

export interface RecurringPayment {
  id: number
  payee_key: string
  display_name: string
  account_id: number
  account_name: string
  bank_name: string
  direction: string
  cadence: RecurringCadence
  payment_type: string
  amount_behaviour: string
  typical_day: number | null
  typical_weekday: number | null
  occurrence_count: number
  amount_median: number
  amount_min: number
  amount_max: number
  amount_latest: number
  annualised_cost: number
  monthly_equivalent: number
  confidence: number
  provisional: boolean
  price_rise: boolean
  missed: boolean
  first_seen: string | null
  last_seen: string | null
  next_expected: string | null
  category_id: number | null
  category_name: string
  tier: string | null
  status: RecurringStatus
  aliases: string[]
  merchant_name: string | null
  suggested_category: string | null
  user_edited: boolean
  occurrences: RecurringOccurrence[]
}

export interface RecurringSummary {
  confirmed_monthly_total: number
  confirmed_annualised_total: number
  suggested_count: number
  confirmed_count: number
  dismissed_count: number
  data_from: string | null
  data_to: string | null
  months_of_data: number
}

export interface RecurringListResponse {
  items: RecurringPayment[]
  summary: RecurringSummary
}

export interface RecurringDetectResponse extends RecurringListResponse {
  detected: number
  new_suggestions: number
}

export interface StatementPreviewRow {
  date: string
  description: string
  amount: number // signed: + in, - out
  balance: number | null
  source_file?: string | null
  row_index: number // batch pdf_rows position; flip toggle sends these back
  direction_uncertain: boolean // guessed/disputed direction — check/flip
}

export interface ImportFilePreview {
  filename: string
  file_type: 'csv' | 'pdf'
  total_rows: number
  date_from: string | null
  date_to: string | null
  warnings: string[]
  unparsed_lines: number
  error: string | null
}

export interface CSVPreviewResponse {
  headers: string[]
  rows: string[][]
  total_rows: number
  file_type: 'csv' | 'pdf' | 'mixed'
  pdf_rows: StatementPreviewRow[]
  warnings: string[]
  unparsed_lines: number
  files: ImportFilePreview[]
}

export interface ImportFileResult {
  filename: string
  file_type: 'csv' | 'pdf'
  total_rows: number
  imported: number
  duplicates_flagged: number
  warnings: string[]
  unparsed_lines: number
  error: string | null
}

export interface ImportResult {
  total_rows: number
  imported: number
  auto_categorised: number
  needs_review: number
  duplicates_flagged: number
  duplicate_candidates: DuplicateCandidate[]
  uncategorised_ids: number[]
  internal_transfers_detected?: number
  warnings?: string[]
  unparsed_lines?: number
  files?: ImportFileResult[]
}

export interface DuplicateCandidate {
  csv_row: number
  date: string
  description: string
  amount: number
  existing_id: number
  existing_date: string
  existing_description: string
  existing_amount: number
  source_file?: string | null
}

export type Tier = 'Essential' | 'Optional' | 'Discretionary' | 'Savings' | 'Transfer'
export type FlowType = 'income' | 'spending' | 'transfer'
