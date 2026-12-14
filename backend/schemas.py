"""Pydantic schemas for request/response validation."""
from __future__ import annotations
from datetime import date, datetime
from typing import Optional, List
from pydantic import BaseModel, Field


# ── Auth ──────────────────────────────────────────────
class LoginRequest(BaseModel):
    username: str
    password: str

class LoginResponse(BaseModel):
    token: str
    username: str

class SetupRequest(BaseModel):
    username: str = Field(min_length=3)
    password: str = Field(min_length=8)


# ── Accounts ──────────────────────────────────────────
class AccountCreate(BaseModel):
    bank_name: str
    account_name: str

class AccountUpdate(BaseModel):
    bank_name: Optional[str] = None
    account_name: Optional[str] = None

class BankProfileSchema(BaseModel):
    id: int
    account_id: int
    date_column: int
    description_column: int
    amount_column: Optional[int] = None
    debit_column: Optional[int] = None
    credit_column: Optional[int] = None
    balance_column: Optional[int] = None
    date_format: str
    has_header: bool = True
    class Config:
        from_attributes = True

class AccountResponse(BaseModel):
    id: int
    bank_name: str
    account_name: str
    created_at: datetime
    bank_profile: Optional[BankProfileSchema] = None
    transaction_count: int = 0
    last_import_date: Optional[datetime] = None
    current_balance: Optional[float] = None
    class Config:
        from_attributes = True


# ── Bank Profiles ─────────────────────────────────────
class BankProfileCreate(BaseModel):
    account_id: int
    date_column: int
    description_column: int
    amount_column: Optional[int] = None
    debit_column: Optional[int] = None
    credit_column: Optional[int] = None
    balance_column: Optional[int] = None
    date_format: str = "DD/MM/YYYY"
    has_header: bool = True

class BankProfileUpdate(BaseModel):
    date_column: Optional[int] = None
    description_column: Optional[int] = None
    amount_column: Optional[int] = None
    debit_column: Optional[int] = None
    credit_column: Optional[int] = None
    balance_column: Optional[int] = None
    date_format: Optional[str] = None
    has_header: Optional[bool] = None


# ── Category Groups ───────────────────────────────────
class CategoryGroupCreate(BaseModel):
    name: str

class CategoryGroupResponse(BaseModel):
    id: int
    name: str
    categories: List[CategoryResponse] = []
    transaction_count: int = 0
    total_spend: float = 0.0
    class Config:
        from_attributes = True


# ── Categories ────────────────────────────────────────
class CategoryCreate(BaseModel):
    group_id: int
    name: str
    default_tier: Optional[str] = None

class CategoryUpdate(BaseModel):
    group_id: Optional[int] = None
    name: Optional[str] = None
    default_tier: Optional[str] = None

class CategoryResponse(BaseModel):
    id: int
    group_id: int
    group_name: str = ""
    name: str
    default_tier: Optional[str] = None
    transaction_count: int = 0
    total_spend: float = 0.0
    created_at: datetime
    class Config:
        from_attributes = True


# ── Rules ─────────────────────────────────────────────
class RuleCreate(BaseModel):
    match_pattern: str
    match_type: str = "contains"
    category_id: int
    default_tier: Optional[str] = None

class RuleUpdate(BaseModel):
    match_pattern: Optional[str] = None
    match_type: Optional[str] = None
    category_id: Optional[int] = None
    default_tier: Optional[str] = None

class RuleResponse(BaseModel):
    id: int
    match_pattern: str
    match_type: str
    category_id: int
    category_name: str = ""
    default_tier: Optional[str] = None
    matched_count: int = 0
    created_at: datetime
    class Config:
        from_attributes = True


# ── Transactions ──────────────────────────────────────
class TransactionCreate(BaseModel):
    account_id: int
    date: date
    description: str
    amount: float
    balance: Optional[float] = None
    direction: str  # 'in' or 'out'
    flow_type: Optional[str] = None
    income_type: Optional[str] = None
    tier: Optional[str] = None
    category_id: Optional[int] = None
    item: Optional[str] = None

class TransactionUpdate(BaseModel):
    excluded_from_reports: Optional[bool] = None
    internal_transfer: Optional[bool] = None
    date: Optional[date] = None
    description: Optional[str] = None
    amount: Optional[float] = None
    direction: Optional[str] = None
    flow_type: Optional[str] = None
    income_type: Optional[str] = None
    tier: Optional[str] = None
    category_id: Optional[int] = None
    item: Optional[str] = None

class TransactionResponse(BaseModel):
    id: int
    account_id: int
    account_name: str = ""
    bank_name: str = ""
    parent_id: Optional[int] = None
    date: date
    description: str
    amount: float
    balance: Optional[float] = None
    direction: str
    flow_type: Optional[str] = None
    income_type: Optional[str] = None
    tier: Optional[str] = None
    category_id: Optional[int] = None
    category_name: str = ""
    item: Optional[str] = None
    is_split: bool = False
    rule_id: Optional[int] = None
    excluded_from_reports: bool = False
    internal_transfer: bool = False
    transfer_counterpart_id: Optional[int] = None
    transfer_source: Optional[str] = None
    transfer_override: Optional[str] = None
    children: List[TransactionResponse] = []
    created_at: datetime
    updated_at: datetime
    class Config:
        from_attributes = True

class TransactionSplitRequest(BaseModel):
    """Split a transaction into multiple children."""
    children: List[TransactionSplitChild]

class TransactionSplitChild(BaseModel):
    amount: float
    description: Optional[str] = None
    flow_type: Optional[str] = None
    income_type: Optional[str] = None
    tier: Optional[str] = None
    category_id: Optional[int] = None
    item: Optional[str] = None

class BulkCategoriseRequest(BaseModel):
    transaction_ids: List[int]
    category_id: int
    tier: Optional[str] = None

class BulkFlagsRequest(BaseModel):
    transaction_ids: List[int]
    excluded_from_reports: Optional[bool] = None
    internal_transfer: Optional[bool] = None

class FlipDirectionRequest(BaseModel):
    # Flip money in <-> money out (negate amount) for these transactions.
    # Split families flip as a unit; see routers/transactions.py.
    transaction_ids: List[int]


class ExcludeMatchingRequest(BaseModel):
    # Exclude (or re-include) every transaction from the same payee as
    # this one (normalised-payee match), optionally within one account.
    transaction_id: int
    excluded: bool = True
    same_account_only: bool = False


class TransactionListResponse(BaseModel):
    items: List[TransactionResponse]
    total: int
    page: int
    page_size: int


# ── Import ────────────────────────────────────────────
class StatementPreviewRow(BaseModel):
    """One parsed PDF-statement transaction for the preview step."""
    date: str
    description: str
    amount: float  # signed: + in, - out
    balance: Optional[float] = None
    source_file: Optional[str] = None
    # Position within the batch's combined pdf_rows; the preview's
    # in/out flip toggle sends these back to /process.
    row_index: int = 0
    # Direction guessed or column/chain disagreement — check/flip.
    direction_uncertain: bool = False

class ImportFilePreview(BaseModel):
    """Per-file summary in a (possibly multi-file) import preview."""
    filename: str
    file_type: str  # "csv" | "pdf"
    total_rows: int = 0
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    warnings: List[str] = []
    unparsed_lines: int = 0
    # Set when the file could not be parsed; it is excluded from the
    # batch rather than failing the whole upload.
    error: Optional[str] = None

class CSVPreviewResponse(BaseModel):
    headers: List[str] = []
    rows: List[List[str]] = []
    total_rows: int
    # "csv" uses headers/rows + column mapping; "pdf" is pre-parsed
    # into pdf_rows and skips mapping; "mixed" is both (mapping applies
    # to the CSV files). warnings carry balance-chain breaks /
    # unparsed-line counts so a mis-parse is visible first.
    file_type: str = "csv"
    pdf_rows: List[StatementPreviewRow] = []
    warnings: List[str] = []
    unparsed_lines: int = 0
    files: List[ImportFilePreview] = []

class ImportMappingRequest(BaseModel):
    account_id: int
    date_column: int
    description_column: int
    amount_column: Optional[int] = None
    debit_column: Optional[int] = None
    credit_column: Optional[int] = None
    balance_column: Optional[int] = None
    date_format: str = "DD/MM/YYYY"
    has_header: bool = True
    save_profile: bool = True

class DuplicateCandidate(BaseModel):
    csv_row: int
    date: str
    description: str
    amount: float
    existing_id: int
    existing_date: str
    existing_description: str
    existing_amount: float
    source_file: Optional[str] = None

class ImportFileResult(BaseModel):
    """Per-file outcome of a (possibly multi-file) import."""
    filename: str
    file_type: str  # "csv" | "pdf"
    total_rows: int = 0
    imported: int = 0
    duplicates_flagged: int = 0
    warnings: List[str] = []
    unparsed_lines: int = 0
    error: Optional[str] = None

class ImportResult(BaseModel):
    total_rows: int
    imported: int
    auto_categorised: int
    needs_review: int
    duplicates_flagged: int
    duplicate_candidates: List[DuplicateCandidate] = []
    uncategorised_ids: List[int] = []
    internal_transfers_detected: int = 0
    warnings: List[str] = []
    unparsed_lines: int = 0
    files: List[ImportFileResult] = []

class ImportConfirmRequest(BaseModel):
    """Confirm which duplicates to skip."""
    skip_row_indices: List[int] = []


# ── Dashboard ─────────────────────────────────────────
class MonthlyBreakdown(BaseModel):
    month: str  # "2025-01"
    income_salary: float = 0.0
    income_bonus: float = 0.0
    income_rsu: float = 0.0
    income_investments: float = 0.0
    income_total: float = 0.0
    spending_essential: float = 0.0
    spending_optional: float = 0.0
    spending_discretionary: float = 0.0
    spending_total: float = 0.0
    savings: float = 0.0
    transfers: float = 0.0
    net: float = 0.0

class DashboardKPIs(BaseModel):
    total_income: float
    total_spending: float
    avg_monthly_essential: float
    avg_monthly_essential_optional: float
    total_savings: float
    savings_rate: float  # percentage
    income_change_pct: Optional[float] = None

class DashboardResponse(BaseModel):
    kpis: DashboardKPIs
    monthly_breakdown: List[MonthlyBreakdown]
    date_from: date
    date_to: date
    # So numbers never silently lie: what's been left out of this view
    excluded_count: int = 0
    internal_transfer_count: int = 0


# ── Trends ────────────────────────────────────────────
class CategoryTrend(BaseModel):
    category_name: str
    category_id: Optional[int] = None
    group_name: str = ""
    total: float = 0.0
    avg_monthly: float = 0.0
    # Latest month vs previous month / same month last year (None if no base)
    mom_change: Optional[float] = None
    mom_change_pct: Optional[float] = None
    yoy_change: Optional[float] = None
    yoy_change_pct: Optional[float] = None
    recurring_total: float = 0.0
    one_off_total: float = 0.0
    # [{month, amount, rolling_3, rolling_12, recurring, one_off}, ...]
    data: List[dict]


class CategoryMover(BaseModel):
    category_name: str
    change: float
    change_pct: Optional[float] = None
    latest_month_amount: float
    previous_amount: float

class TierTrend(BaseModel):
    tier: str
    data: List[dict]

class TopCategory(BaseModel):
    category_name: str
    total: float
    percentage: float

class TrendsResponse(BaseModel):
    category_trends: List[CategoryTrend]
    tier_trends: List[TierTrend]
    income_vs_spending: List[dict]
    top_categories: List[TopCategory]
    months: List[str] = []
    mom_movers: List[CategoryMover] = []
    yoy_movers: List[CategoryMover] = []
    account_id: Optional[int] = None
    excluded_count: int = 0
    internal_transfer_count: int = 0


# ── Recurring payments ────────────────────────────────
class RecurringOccurrence(BaseModel):
    transaction_id: int
    date: date
    description: str
    amount: float
    excluded_from_reports: bool = False
    internal_transfer: bool = False


class RecurringPaymentResponse(BaseModel):
    id: int
    payee_key: str
    display_name: str
    account_id: int
    account_name: str = ""
    bank_name: str = ""
    direction: str
    cadence: str
    payment_type: str
    amount_behaviour: str
    typical_day: Optional[int] = None
    typical_weekday: Optional[int] = None
    occurrence_count: int
    amount_median: float
    amount_min: float
    amount_max: float
    amount_latest: float
    annualised_cost: float
    monthly_equivalent: float
    confidence: float
    provisional: bool
    price_rise: bool
    missed: bool = False
    first_seen: Optional[date] = None
    last_seen: Optional[date] = None
    next_expected: Optional[date] = None
    category_id: Optional[int] = None
    category_name: str = ""
    tier: Optional[str] = None
    status: str
    # Learned variant payee keys + merchant knowledge-base classification
    aliases: List[str] = []
    merchant_name: Optional[str] = None
    suggested_category: Optional[str] = None
    user_edited: bool = False
    occurrences: List[RecurringOccurrence] = []


class RecurringSummary(BaseModel):
    confirmed_monthly_total: float
    confirmed_annualised_total: float
    suggested_count: int
    confirmed_count: int
    dismissed_count: int
    # Coverage honesty: how much history detection had to work with
    data_from: Optional[date] = None
    data_to: Optional[date] = None
    months_of_data: float = 0.0


class RecurringListResponse(BaseModel):
    items: List[RecurringPaymentResponse]
    summary: RecurringSummary


class RecurringDetectRequest(BaseModel):
    account_id: Optional[int] = None
    include_transfers: bool = False
    include_income: bool = False


class RecurringDetectResponse(BaseModel):
    detected: int
    new_suggestions: int
    items: List[RecurringPaymentResponse]
    summary: RecurringSummary


class RecurringUpdate(BaseModel):
    status: Optional[str] = None  # suggested | confirmed | dismissed | ended
    display_name: Optional[str] = None
    category_id: Optional[int] = None
    tier: Optional[str] = None
    create_rule: bool = False  # on confirm: auto-categorise future imports
    # Forget the learned decision: back to suggested, aliases cleared,
    # name/category editable by detection again.
    reset_learned: bool = False


# ── Internal transfers ────────────────────────────────
class TransferLeg(BaseModel):
    transaction_id: int
    date: date
    description: str
    amount: float
    account_id: int
    account_name: str = ""
    bank_name: str = ""


class TransferReviewItem(BaseModel):
    id: int  # a transaction id in the pair (unmark/mark acts on the pair)
    amount: float
    source: Optional[str] = None  # auto_pair | auto_one_sided | manual
    out_transaction: Optional[TransferLeg] = None
    in_transaction: Optional[TransferLeg] = None


class TransferSummary(BaseModel):
    pair_count: int = 0
    one_sided_count: int = 0
    manual_count: int = 0
    total_marked: int = 0


class TransferListResponse(BaseModel):
    items: List[TransferReviewItem]
    summary: TransferSummary


class TransferDetectRequest(BaseModel):
    window_days: int = Field(default=3, ge=0, le=14)


class TransferDetectResponse(TransferListResponse):
    pairs_detected: int = 0
    one_sided_detected: int = 0
    window_days: int = 3


class TransferMarkRequest(BaseModel):
    counterpart_id: Optional[int] = None


# ── Export ────────────────────────────────────────────
class ExportResponse(BaseModel):
    filename: str
    size_bytes: int


# Fix forward references
TransactionSplitRequest.model_rebuild()
CategoryGroupResponse.model_rebuild()
TransactionResponse.model_rebuild()
