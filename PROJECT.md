# Budget App — Project Brief

> Read this file to get full context on the budget app project.

## What Is It

Self-hosted personal finance tracker for Nick. Deployed on a Raspberry Pi 4 (hostname `drpi`, 8GB RAM). Live at `https://192.168.2.198:8443` (self-signed SSL).

## Stack

- **Backend:** Python 3.12 / FastAPI / SQLAlchemy / SQLite
- **Frontend:** React 18 / Vite / TypeScript / Shadcn-ui / Tailwind / Recharts
- **Repo:** `git@github.com:nsmeaton/budget.git`
- **Push command:** `GIT_SSH_COMMAND="ssh -i ~/.ssh/id_ed25519 -o StrictHostKeyChecking=no" git push`

## File Layout

```
budget/
├── backend/
│   ├── main.py              # FastAPI app entry point
│   ├── database.py          # SQLAlchemy engine, session (uses BUDGET_DATA_DIR env)
│   ├── models.py            # ORM models (User, Account, Transaction, Category, CategoryGroup, Rule)
│   ├── schemas.py           # Pydantic request/response schemas
│   ├── auth.py              # JWT auth helpers
│   ├── seed.py              # Default category/group seeding
│   ├── routers/
│   │   ├── auth.py          # Login, setup, user info
│   │   ├── accounts.py      # Account CRUD
│   │   ├── bank_profiles.py # CSV column mapping profiles per account
│   │   ├── categories.py    # Category & group CRUD (sorted by group→name)
│   │   ├── dashboard.py     # KPI cards, monthly breakdown
│   │   ├── import_csv.py    # CSV upload, preview, confirm (uses Form() not Pydantic body)
│   │   ├── rules.py         # Rule CRUD + apply_rules + POST /api/rules/apply-all
│   │   ├── transactions.py  # CRUD, split, bulk-categorise, bulk-delete
│   │   ├── trends.py        # Category trends, tier trends, income vs spending, top categories
│   │   └── export.py        # CSV export
│   └── tests/               # 160 pytest tests (conftest.py has test DB fixture)
│       ├── test_auth.py
│       ├── test_accounts.py
│       ├── test_categories.py
│       ├── test_dashboard.py
│       ├── test_export.py
│       ├── test_import.py
│       ├── test_rules.py
│       ├── test_transactions.py
│       └── test_trends.py
├── frontend/
│   ├── src/
│   │   ├── App.tsx                    # Routes, providers (Auth, DateRange, Privacy)
│   │   ├── main.tsx                   # Entry point
│   │   ├── api/client.ts             # Axios instance with JWT interceptor
│   │   ├── types/index.ts            # TypeScript types (must stay in sync with schemas.py)
│   │   ├── lib/utils.ts              # formatCurrency, maskedCurrency, MASKED_AMOUNT
│   │   ├── contexts/
│   │   │   ├── AuthContext.tsx        # JWT auth state
│   │   │   ├── DateRangeContext.tsx   # Global date range filter (year picker)
│   │   │   └── PrivacyContext.tsx     # Hide amounts toggle (persists to localStorage)
│   │   ├── components/
│   │   │   ├── layout/
│   │   │   │   ├── AppLayout.tsx      # Sidebar + header (privacy toggle = eye icon top-right)
│   │   │   │   ├── Sidebar.tsx        # Nav links
│   │   │   │   └── DateRangePicker.tsx
│   │   │   ├── shared/
│   │   │   │   ├── AmountDisplay.tsx  # Renders £ amounts (green/red/grey based on tier+direction)
│   │   │   │   ├── TierBadge.tsx      # Coloured tier pills
│   │   │   │   ├── EditTransactionModal.tsx
│   │   │   │   ├── SplitTransactionModal.tsx
│   │   │   │   └── ConfirmDialog.tsx
│   │   │   └── ui/                    # Shadcn components (button, card, dialog, select, etc.)
│   │   └── pages/
│   │       ├── LoginPage.tsx
│   │       ├── DashboardPage.tsx      # KPIs, spending chart, savings chart, top categories, breakdown table
│   │       ├── MonthOverviewPage.tsx  # Month picker, KPIs, 4 charts (2x2), transaction table
│   │       ├── TrendsPage.tsx         # Line/bar charts for categories, tiers, income vs spending
│   │       ├── TransactionsPage.tsx   # Filterable/sortable/paginated table, bulk actions
│   │       ├── ImportPage.tsx         # CSV upload, column mapping, preview, confirm
│   │       ├── CategoriesPage.tsx     # Category & group management
│   │       ├── RulesPage.tsx          # Rule management + Apply All Rules button
│   │       └── AccountsPage.tsx       # Account management with balances
│   └── e2e/                           # Playwright E2E tests (if set up)
├── scripts/
│   └── start.sh                       # Uvicorn launch script
└── venv/                              # Python virtualenv
```

## Key Design Decisions

- **Five tiers:** Essential, Optional, Discretionary, Savings, Transfer
- **Savings & Transfer are neutral** — excluded from spending totals, shown grey in UI
- **Four income types:** Salary, Bonus, RSU, Investments — income doesn't need a tier
- **AmountDisplay logic:** Check tier/flow_type *before* direction (was a bug, fixed)
- **Conflicting rules** (multiple rules match same description) are flagged, not auto-resolved
- **Privacy toggle:** Eye icon top-right, masks all £ values to `£•••••`, persists to localStorage

## Deploy to Pi

```bash
cd ~/budget && git pull
cd frontend && npm run build    # only if frontend changed
sudo systemctl restart budget
```

- systemd service: `User=nsmeaton`
- DB path: `BUDGET_DATA_DIR=/home/nsmeaton/budget/data`
- SSH deploy key: `~/.ssh/id_ed25519`

## Known Gotchas

| Issue | Fix |
|-------|-----|
| `<SelectItem value="">` crashes (Radix) | Use `__none__` sentinel, filter before API call |
| Recharts Tooltip `formatter` type error | Use `(value: any) => formatCurrency(Number(value))` |
| Recharts Pie label `percent` can be undefined | Use `(percent ?? 0)` + `: any` annotation |
| Import endpoint expects `Form()` params | Not Pydantic body — it's multipart file upload |
| Split transactions | Backend expects `{children: [...]}` wrapper, compares absolute amounts, preserves parent sign |
| Co-Op CSV format | "Money In"/"Money Out" columns (not "Amount"), dates YYYY-MM-DD |
| Pi git pull diverged | Run `git config pull.rebase true` then `git pull` |

## Tests

- **Backend:** 160 pytest tests — `cd backend && pytest`
- **Frontend:** 52 vitest tests — `cd frontend && npm test`
- **E2E:** Playwright suite (in progress)
- TSconfig excludes test files from production build

## Current State (as of 2026-12-14)

Recurring payments + extended trends shipped (14 Dec 2026, not yet deployed to Pi):
- `backend/recurring.py` detection (payee normalisation, weekly/fortnightly/
  4-weekly/monthly/quarterly/annual cadences, weekend-shifted DDs, Feb
  month-end clamping, price-rise + missed flags); `recurring_payments` table,
  `Transaction.recurring_payment_id` (init_db migrates existing DBs).
- Confirm/dismiss only — detection creates suggestions, never auto-accepts.
  Confirm can optionally create a categorisation Rule.
- Trends: all categories, rolling 3/12 averages, MoM/YoY movers, recurring
  vs one-off split (confirmed recurring only), account filter everywhere
  (Dashboard, Month Overview, Trends, Recurring; Transactions already had it).
- Tests: backend 158 passing (28 pre-existing failures in import/transactions
  route ordering, unchanged), frontend 55 passing, production build clean.

Classification intelligence (14 Dec 2026, not yet deployed):
- Feedback learning: `recurring_payments.aliases` (JSON variant payee keys)
  + `merchant_name`/`suggested_category` columns (init_db migrates).
  Detection matches existing rows by exact key, learned alias, fuzzy
  variant or same merchant (same account/direction) — dismissed variants
  stay dismissed, confirmed variants auto-link and inherit Nick's
  category (propagated to uncategorised occurrences only, never
  overwriting). Pre-fuzzy variant duplicate rows merge (decision wins).
  PATCH `reset_learned: true` forgets a decision; UI shows aliases,
  recognised merchant, suggested category, and a reset button.
- UK merchant knowledge base: `backend/merchants.json` (105 originators:
  energy, water, council tax generic, TV licence, telecoms/mobile,
  insurers, streaming, gyms, charities...) + `backend/merchants.py`.
  Labels/classifies, suggests category (adopted if Nick has one by that
  name), boosts confidence; expected cadence/payment type are priors only.
- Fuzzy payee normalisation: core-token equality (generic/company tokens
  stripped), same-merchant, token Jaccard >= 0.75, difflib >= 0.90 with
  shared first token. Subset alone never merges (Sky vs Sky Mobile,
  Amazon Prime vs Amazon Music stay separate). Stdlib only.
- Seed gained Streaming / TV Licence / Charity / Insurance categories
  (fresh DBs only; existing DBs just show the suggestion).
- Tests: backend 174 passing (16 new in test_recurring_classification.py;
  28 pre-existing failures unchanged), frontend 55 passing, build clean.

Internal transfers + report exclusion (14 Dec 2026, not yet deployed):
- `Transaction.internal_transfer` / `transfer_counterpart_id` /
  `transfer_source` (auto_pair|auto_one_sided|manual) /
  `transfer_override` (internal|not_internal, Nick's decision always
  wins) and `excluded_from_reports` columns (init_db migrates).
- `backend/transfers.py`: matched-pair detection (exact amount to the
  penny — no tolerance, deliberately; window default 3 days, in-leg may
  post 1 day early; needs a description/classification signal on at
  least one side so equal-amount coincidences don't pair; one-to-one,
  best score/nearest date) + strong one-sided detection (existing
  Transfer tier/flow, own name/savings/other-account/bank-name signals)
  for when the counterpart account isn't imported. Re-detection clears
  auto marks only. Runs automatically after CSV import too.
- Internal transfers count as null and excluded transactions are left
  out of dashboard, month overview, trends (incl. movers/rolling),
  category totals and recurring detection. Dashboard/trends responses
  carry excluded_count + internal_transfer_count; UI shows
  "N transactions excluded · M internal transfers ignored".
- UI: Transactions badges + report-status filter + row/bulk toggles +
  exclude-all-from-payee (normalised payee) + internal-transfer review
  dialog (unmark/reset); Month Overview badges/toggle/note; Dashboard
  and Trends notes; recurring occurrences badged. Split children
  inherit both flags. Confirmed recurring whose occurrences are all
  excluded/internal keeps its status but stats zero on re-detect.
- Tests: backend 193 passing (19 new in test_transfers_exclusions.py;
  28 pre-existing failures unchanged), frontend 60 passing, build clean.

## Previous State (as of 2026-04-22)

No open bugs. All features working. Last features shipped:
- Top Spending Categories chart on Dashboard
- Spending by Category pie on Month Overview
- Category dropdown sorted by group → name
- Privacy toggle across all pages
- Apply All Rules (retroactive)
- Month Overview page with KPIs + charts
- Bulk delete, sortable headers, page navigation, uncategorised filter

## API Endpoints Quick Reference

| Method | Path | Notes |
|--------|------|-------|
| POST | `/api/auth/setup` | First-time user creation |
| POST | `/api/auth/login` | Returns JWT |
| GET | `/api/dashboard` | KPIs + monthly breakdown (date_from/date_to params) |
| GET | `/api/trends` | All-category trends, rolling averages, movers, recurring split (account_id filter) |
| GET/POST/PUT/DELETE | `/api/transactions` | CRUD + filtering/sorting/pagination |
| POST | `/api/transactions/{id}/split` | Split into children `{children: [...]}` |
| POST | `/api/transactions/bulk-categorise` | Bulk update category/tier |
| DELETE | `/api/transactions/bulk-delete` | Bulk delete by IDs |
| POST | `/api/import/preview` | Upload CSV, returns preview rows |
| POST | `/api/import/confirm` | Confirm import |
| GET/POST/PUT/DELETE | `/api/categories` | Category CRUD (sorted by group→name) |
| GET/POST | `/api/categories/groups` | Category group CRUD |
| GET/POST/PUT/DELETE | `/api/rules` | Rule CRUD |
| POST | `/api/rules/apply-all` | Retroactively apply all rules |
| GET/POST/PUT/DELETE | `/api/accounts` | Account CRUD |
| GET | `/api/export` | CSV export |
| GET | `/api/recurring` | List recurring payments + summary (account_id/status filters) |
| POST | `/api/recurring/detect` | Run detection, returns suggestions |
| PATCH | `/api/recurring/{id}` | Confirm/dismiss/rename/recategorise |
| GET | `/api/transfers` | Internal-transfer review list + summary |
| POST | `/api/transfers/detect` | Run detection (`window_days`, default 3) |
| POST | `/api/transfers/{id}/mark|unmark|reset` | Manual override / forget decision |
| POST | `/api/transactions/bulk-flags` | Bulk exclude/include, mark/unmark internal |
| POST | `/api/transactions/exclude-matching` | Exclude/include all from same payee |
| POST | `/api/transactions/flip-direction` | Flip in/out (split families as unit, transfer re-detect, recurring unlink) |

PDF statement import (14 Dec 2026, not yet deployed):
- Co-op CSV export ignores date ranges, so the wizard also accepts PDF
  statements: account → upload → parsed preview (warnings shown) →
  duplicates → auto-match → review; mapping step skipped for PDF.
- `backend/pdf_statement.py` (pypdf, added to requirements — Pi needs
  `venv/bin/pip install -r backend/requirements.txt` on deploy):
  Co-op layout (25 tx/statement, 'S'/'OD/S' subtotal skipped, wrapped
  descriptions), sign recovered from the running-balance chain,
  balance-chain breaks + unparsed lines reported as warnings, never
  silently imported. Scanned/image PDFs unsupported (no text layer).
- Shared `_import_rows` core: duplicates, rules, transfer detection
  identical for CSV and PDF. Tests: backend 210 passing (12 new in
  test_import_pdf.py, synthetic PDFs; 28 pre-existing failures
  unchanged), frontend 60 passing, build clean.

Multi-file import (14 Dec 2026, not yet deployed):
- Wizard upload accepts many files at once (drag-drop/picker, PDF+CSV
  mixed, one account; cap 100 files / 50 MB total, clear error).
  Combined preview: per-file summary (rows, date range, warnings or
  exclusion reason) + combined parsed table with source file; CSV
  column mapping applies to every CSV in the batch. A file that fails
  to parse is excluded with its reason, not fatal (400 only if all fail).
- `_import_batch` core: duplicates vs DB and within the batch
  (overlapping statements / same file twice dedupe), per-file
  UploadedFile records + per-file result counts, one commit, transfer
  detection once at the end. Legacy single `file` field still accepted.
- Tests: backend 220 passing (10 new in test_import_multi.py; 28
  pre-existing failures unchanged), frontend 60 passing, build clean.

PDF sign detection fix (14 Dec 2026, not yet deployed):
- Real Co-op layout is Summary | Date | Description | Money out |
  Money in | Balance with a dated 'BROUGHT FORWARD ... OD' opening
  row. The dated row previously parsed as a transaction and never
  seeded the balance chain, so a first salary credit was guessed as
  money out.
- `pdf_statement.py` now parses by column position first (pypdf
  visitor coordinates; amount right-edge vs Money out/in/Balance
  header geometry; Summary sidebar fragments dropped). BROUGHT/
  CARRIED FORWARD seed/close the chain (OD/DR negative). Balance
  chain is validation: column/chain direction disagreement warns +
  flags the row. Text fallback also handles dated BF/CF and
  Summary-prefix dates; guessed directions set `direction_uncertain`.
- Preview rows carry `row_index` + `direction_uncertain`; UI shows a
  'check direction' badge and per-row Flip in/out toggle, sent to
  /process as `pdf_flip_rows` (JSON indices) so flips persist through
  duplicates/auto-match.
- Tests: backend 227 passing (7 new in test_import_pdf_columns.py,
  synthetic positioned PDFs; 28 pre-existing failures unchanged),
  frontend 60 passing, build clean.

PDF /A85 crash fix (14 Dec 2026, not yet deployed):
- Real Co-op PDFs use the abbreviated /A85 stream filter (ToUnicode
  CMap); pypdf 7 removed abbreviated filter names and raised
  DeprecationError in extract_text, 500ing the preview.
- `pdf_statement.py`: pypdf stays primary; on any extraction failure
  it falls back to pdfminer.six (accepts /A85 etc.) for both text and
  positioned fragments (LTChar grouping: lines by y, fragments split
  at column-width x gaps), so column-position parsing still works.
  pdfminer.six==20260107 added to requirements (Python >=3.10; Pi is
  3.11) — deploy needs `venv/bin/pip install -r backend/requirements.txt`.
- Import router: preview/process now catch ALL per-file parse
  exceptions (PDF and CSV), excluding that file with a readable
  reason; 400 with reasons only if every file fails.
- Tests: backend 233 passing (6 new in test_import_pdf_a85.py incl.
  hand-crafted /A85 statement + batch-survives-crash; 28 pre-existing
  failures unchanged), frontend 60 passing.

Flip in/out for existing transactions (14 Dec 2026, not yet deployed):
- `POST /api/transactions/flip-direction` {transaction_ids} negates
  amount + direction for correcting mis-parsed imports post-hoc
  (salary imported as money out). Transactions page row + bulk
  "Flip in/out" actions with count confirmation.
- Split families flip as a unit (child selection flips parent +
  siblings). Transfer flags/overrides on flipped rows and their
  counterparts reset, then transfer detection re-runs (flipping both
  legs re-pairs; a lone leg may come back one-sided). Recurring
  links on flipped rows dropped (direction is part of recurring
  identity) — re-run Recurring detection to relink; UI alerts when
  links were dropped. flow_type income<->spending swaps, transfer
  untouched, income_type cleared when becoming money out.
- Tests: 9 new in test_flip_direction.py.
