"""Trends router — per-category trend analysis, tier breakdown, top categories.

Category trends cover *every* category (not just the top 5): monthly totals
over a continuous month range, 3- and 12-month rolling averages, month-on-
month and year-on-year movers, and a recurring vs one-off split based on
confirmed recurring payments. Everything can be filtered by account, so
Co-op and Monzo can be looked at separately or together.
"""
from datetime import date, datetime
from typing import Optional
from collections import defaultdict

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import RecurringPayment, Transaction, User
from ..schemas import (
    CategoryMover, CategoryTrend, TierTrend, TopCategory, TrendsResponse,
)
from ..auth import get_current_user

router = APIRouter(prefix="/api/trends", tags=["trends"])


def _month_range(date_from: date, date_to: date) -> list[str]:
    months = []
    year, month = date_from.year, date_from.month
    while (year, month) <= (date_to.year, date_to.month):
        months.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return months


def _rolling(values: list[float], window: int) -> list[Optional[float]]:
    out: list[Optional[float]] = []
    for i in range(len(values)):
        chunk = values[max(0, i - window + 1): i + 1]
        out.append(round(sum(chunk) / len(chunk), 2) if chunk else None)
    return out


def _change(latest: float, previous: Optional[float]):
    if previous is None:
        return None, None
    change = round(latest - previous, 2)
    pct = round(change / previous * 100, 1) if previous else None
    return change, pct


@router.get("", response_model=TrendsResponse)
def get_trends(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    account_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not date_from:
        date_from = date(datetime.now().year, 1, 1)
    if not date_to:
        date_to = date(datetime.now().year, 12, 31)

    def base_query():
        q = db.query(Transaction).filter(
            Transaction.date >= date_from,
            Transaction.date <= date_to,
        )
        if account_id:
            q = q.filter(Transaction.account_id == account_id)
        return q

    txs = base_query().filter(
        Transaction.is_split == False,
        Transaction.parent_id.is_(None),
    ).all()
    split_children = base_query().filter(
        Transaction.parent_id.isnot(None),
    ).all()
    visible_txs = txs + split_children
    excluded_count = sum(1 for t in visible_txs if t.excluded_from_reports)
    internal_transfer_count = sum(
        1 for t in visible_txs
        if t.internal_transfer and not t.excluded_from_reports)
    all_txs = [t for t in visible_txs
               if not t.excluded_from_reports and not t.internal_transfer]

    # Confirmed recurring payments drive the recurring vs one-off split.
    confirmed_ids = {
        rp.id for rp in db.query(RecurringPayment.id)
        .filter(RecurringPayment.status == "confirmed").all()
    }
    parent_recurring = {}
    if split_children:
        parent_ids = {t.parent_id for t in split_children}
        parent_recurring = {
            t.id: t.recurring_payment_id
            for t in db.query(Transaction.id, Transaction.recurring_payment_id)
            .filter(Transaction.id.in_(parent_ids)).all()
        }

    def is_recurring(tx) -> bool:
        rp_id = tx.recurring_payment_id or parent_recurring.get(tx.parent_id)
        return rp_id in confirmed_ids

    months = _month_range(date_from, date_to)

    # Per-category monthly totals (all categories), with recurring split.
    # Keyed by category id (None = Uncategorised) so same-named categories
    # in different groups don't merge.
    cat_month: dict = defaultdict(lambda: defaultdict(float))
    cat_recurring_month: dict = defaultdict(lambda: defaultdict(float))
    cat_meta: dict = {}

    for tx in all_txs:
        if tx.direction != "out" or tx.tier in ("Savings", "Transfer"):
            continue
        key = tx.category_id
        if key not in cat_meta:
            cat_meta[key] = {
                "name": tx.category.name if tx.category else "Uncategorised",
                "group": tx.category.group.name if tx.category and tx.category.group else "",
            }
        month_key = tx.date.strftime("%Y-%m")
        cat_month[key][month_key] += abs(tx.amount)
        if is_recurring(tx):
            cat_recurring_month[key][month_key] += abs(tx.amount)

    category_trends = []
    for key, meta in cat_meta.items():
        amounts = [round(cat_month[key].get(m, 0.0), 2) for m in months]
        recurring = [round(cat_recurring_month[key].get(m, 0.0), 2) for m in months]
        rolling_3 = _rolling(amounts, 3)
        rolling_12 = _rolling(amounts, 12)
        data = [
            {
                "month": m,
                "amount": amounts[i],
                "rolling_3": rolling_3[i],
                "rolling_12": rolling_12[i],
                "recurring": recurring[i],
                "one_off": round(amounts[i] - recurring[i], 2),
            }
            for i, m in enumerate(months)
        ]
        total = round(sum(amounts), 2)
        active_months = [a for a in amounts if a > 0]
        latest_idx = len(amounts) - 1
        mom_change, mom_pct = _change(
            amounts[latest_idx],
            amounts[latest_idx - 1] if latest_idx >= 1 else None,
        )
        yoy_change, yoy_pct = _change(
            amounts[latest_idx],
            amounts[latest_idx - 12] if latest_idx >= 12 else None,
        )
        category_trends.append(CategoryTrend(
            category_name=meta["name"],
            category_id=key,
            group_name=meta["group"],
            total=total,
            avg_monthly=round(total / len(active_months), 2) if active_months else 0.0,
            mom_change=mom_change,
            mom_change_pct=mom_pct,
            yoy_change=yoy_change,
            yoy_change_pct=yoy_pct,
            recurring_total=round(sum(recurring), 2),
            one_off_total=round(total - sum(recurring), 2),
            data=data,
        ))
    category_trends.sort(key=lambda c: c.total, reverse=True)

    def movers(change_attr, pct_attr, offset):
        result = []
        for ct in category_trends:
            change = getattr(ct, change_attr)
            if change is None or change == 0:
                continue
            latest = ct.data[-1]["amount"] if ct.data else 0.0
            previous = ct.data[-1 - offset]["amount"] if len(ct.data) > offset else 0.0
            result.append(CategoryMover(
                category_name=ct.category_name,
                change=change,
                change_pct=getattr(ct, pct_attr),
                latest_month_amount=latest,
                previous_amount=previous,
            ))
        result.sort(key=lambda m: abs(m.change), reverse=True)
        return result[:10]

    # Tier breakdown over time
    tier_month: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for tx in all_txs:
        if tx.direction != "out" or tx.tier in ("Savings", "Transfer", None):
            continue
        tier_month[tx.tier][tx.date.strftime("%Y-%m")] += abs(tx.amount)

    tier_trends = []
    for tier in ["Essential", "Optional", "Discretionary"]:
        data = [{"month": m, "amount": round(tier_month[tier].get(m, 0), 2)} for m in months]
        tier_trends.append(TierTrend(tier=tier, data=data))

    # Income vs spending
    income_month: dict[str, float] = defaultdict(float)
    spending_month: dict[str, float] = defaultdict(float)
    savings_month: dict[str, float] = defaultdict(float)
    for tx in all_txs:
        month_key = tx.date.strftime("%Y-%m")
        if tx.direction == "in":
            income_month[month_key] += tx.amount
        elif tx.tier == "Savings":
            savings_month[month_key] += abs(tx.amount)
        elif tx.tier != "Transfer" and tx.direction == "out":
            spending_month[month_key] += abs(tx.amount)

    income_vs_spending = [
        {"month": m, "income": round(income_month.get(m, 0), 2),
         "spending": round(spending_month.get(m, 0), 2),
         "savings": round(savings_month.get(m, 0), 2)}
        for m in months
        if income_month.get(m) or spending_month.get(m) or savings_month.get(m)
    ]

    # Top categories (by name, as before, for the dashboard)
    cat_totals: dict[str, float] = defaultdict(float)
    for ct in category_trends:
        cat_totals[ct.category_name] += ct.total
    total_spending = sum(cat_totals.values())
    top_categories = []
    for cat_name, total in sorted(cat_totals.items(), key=lambda x: x[1], reverse=True)[:10]:
        pct = (total / total_spending * 100) if total_spending > 0 else 0
        top_categories.append(TopCategory(
            category_name=cat_name, total=round(total, 2), percentage=round(pct, 1)
        ))

    return TrendsResponse(
        category_trends=category_trends,
        tier_trends=tier_trends,
        income_vs_spending=income_vs_spending,
        top_categories=top_categories,
        months=months,
        mom_movers=movers("mom_change", "mom_change_pct", 1),
        yoy_movers=movers("yoy_change", "yoy_change_pct", 12),
        account_id=account_id,
        excluded_count=excluded_count,
        internal_transfer_count=internal_transfer_count,
    )
