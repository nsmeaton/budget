"""Recurring payments router — detection, confirm/dismiss, summary.

Detection only suggests; nothing is auto-accepted. Re-running detection is
idempotent: stats refresh in place, Nick's confirm/dismiss/rename decisions
are preserved. Feedback learning: each row remembers the variant payee keys
seen for it (aliases), and detection matches new occurrences against
payee_key + aliases + fuzzy/merchant equivalence — so a dismissed payee
reappearing under a variant description stays dismissed, and a confirmed
one auto-links its new occurrences (inheriting Nick's category).
"""
import json
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Category, RecurringPayment, Rule, Transaction, User
from ..recurring import detect_recurring, same_payee
from ..schemas import (
    RecurringDetectRequest,
    RecurringDetectResponse,
    RecurringListResponse,
    RecurringOccurrence,
    RecurringPaymentResponse,
    RecurringSummary,
    RecurringUpdate,
)
from ..auth import get_current_user

router = APIRouter(prefix="/api/recurring", tags=["recurring"])

VALID_STATUSES = {"suggested", "confirmed", "dismissed", "ended"}

# When variant rows created before fuzzy matching merge into one, a row
# carrying Nick's decision wins over a bare suggestion; confirmed wins
# over dismissed (he confirmed the payment, dismissed a duplicate).
_STATUS_PRIORITY = {"confirmed": 3, "dismissed": 2, "ended": 1, "suggested": 0}


def _aliases(rp: RecurringPayment) -> list:
    try:
        return json.loads(rp.aliases or "[]")
    except (ValueError, TypeError):
        return []


def _set_aliases(rp: RecurringPayment, aliases) -> None:
    rp.aliases = json.dumps(sorted(set(aliases)))


def _row_matches(rp: RecurringPayment, det) -> bool:
    """Does this existing row represent the same payee as a detection?

    Exact key, learned alias, fuzzy variant, or same known merchant —
    always within the same account and direction.
    """
    if rp.account_id != det.account_id or rp.direction != det.direction:
        return False
    known_keys = [rp.payee_key] + _aliases(rp)
    det_keys = [det.payee_key] + list(det.aliases)
    if set(known_keys) & set(det_keys):
        return True
    if rp.merchant_name and det.merchant_name \
            and rp.merchant_name == det.merchant_name:
        return True
    return any(same_payee(known, det_key)
               for known in known_keys for det_key in det_keys)


def _find_or_merge(db: Session, det, cache: list):
    """Find the existing row for a detection, merging variant duplicates.

    `cache` is the in-memory list of all rows (kept in sync as rows are
    created/merged during a detection run). Returns (row, is_new).
    """
    matches = [rp for rp in cache if _row_matches(rp, det)]
    if not matches:
        rp = RecurringPayment(
            payee_key=det.payee_key,
            display_name=det.display_name,
            account_id=det.account_id,
            direction=det.direction,
            cadence=det.cadence,
            status="suggested",
        )
        db.add(rp)
        db.flush()
        cache.append(rp)
        return rp, True

    matches.sort(key=lambda r: (_STATUS_PRIORITY.get(r.status, 0),
                                bool(r.user_edited), r.id), reverse=True)
    winner, losers = matches[0], matches[1:]
    learned = set(_aliases(winner)) | {winner.payee_key}
    for loser in losers:
        learned |= set(_aliases(loser)) | {loser.payee_key}
        # Reassign occurrences, then drop the duplicate row. Unique index
        # is on (payee_key, account, direction), so delete before any
        # payee_key change on the winner.
        db.query(Transaction).filter(
            Transaction.recurring_payment_id == loser.id
        ).update({"recurring_payment_id": winner.id})
        cache.remove(loser)
        db.delete(loser)
    if losers:
        db.flush()
    # Remember every variant key seen, including this detection's.
    learned |= set(det.aliases) | {det.payee_key}
    learned.discard(winner.payee_key)
    _set_aliases(winner, learned)
    return winner, False


def _resolve_category(db: Session, name: Optional[str]) -> Optional[Category]:
    if not name:
        return None
    return (
        db.query(Category)
        .filter(Category.name.ilike(name))
        .first()
    )


def _propagate_category(db: Session, rp: RecurringPayment) -> None:
    """Nick's category choice flows to linked occurrences that have none.

    Never overwrites a category already set on a transaction.
    """
    if not rp.category_id:
        return
    q = db.query(Transaction).filter(
        Transaction.recurring_payment_id == rp.id,
        Transaction.category_id.is_(None),
    )
    for tx in q.all():
        tx.category_id = rp.category_id
        if rp.tier and not tx.tier:
            tx.tier = rp.tier


def _is_missed(rp: RecurringPayment, as_of: date) -> bool:
    """Next expected date has passed (with grace) and nothing arrived."""
    if rp.status not in ("suggested", "confirmed") or not rp.next_expected:
        return False
    return (as_of - rp.next_expected).days > 5


def _to_response(db: Session, rp: RecurringPayment, as_of: date) -> RecurringPaymentResponse:
    occurrences = (
        db.query(Transaction)
        .filter(Transaction.recurring_payment_id == rp.id)
        .order_by(Transaction.date, Transaction.id)
        .all()
    )
    return RecurringPaymentResponse(
        id=rp.id,
        payee_key=rp.payee_key,
        display_name=rp.display_name,
        account_id=rp.account_id,
        account_name=rp.account.account_name if rp.account else "",
        bank_name=rp.account.bank_name if rp.account else "",
        direction=rp.direction,
        cadence=rp.cadence,
        payment_type=rp.payment_type,
        amount_behaviour=rp.amount_behaviour,
        typical_day=rp.typical_day,
        typical_weekday=rp.typical_weekday,
        occurrence_count=rp.occurrence_count,
        amount_median=rp.amount_median,
        amount_min=rp.amount_min,
        amount_max=rp.amount_max,
        amount_latest=rp.amount_latest,
        annualised_cost=rp.annualised_cost,
        monthly_equivalent=round(rp.annualised_cost / 12, 2),
        confidence=rp.confidence,
        provisional=rp.provisional,
        price_rise=rp.price_rise,
        missed=_is_missed(rp, as_of),
        first_seen=rp.first_seen,
        last_seen=rp.last_seen,
        next_expected=rp.next_expected,
        category_id=rp.category_id,
        category_name=rp.category.name if rp.category else "",
        tier=rp.tier,
        status=rp.status,
        aliases=_aliases(rp),
        merchant_name=rp.merchant_name,
        suggested_category=rp.suggested_category,
        user_edited=bool(rp.user_edited),
        occurrences=[
            RecurringOccurrence(
                transaction_id=t.id, date=t.date,
                description=t.description, amount=t.amount,
                excluded_from_reports=bool(t.excluded_from_reports),
                internal_transfer=bool(t.internal_transfer),
            )
            for t in occurrences
        ],
    )


def _summary(db: Session, account_id: Optional[int]) -> RecurringSummary:
    q = db.query(RecurringPayment)
    if account_id:
        q = q.filter(RecurringPayment.account_id == account_id)
    rows = q.all()
    confirmed = [r for r in rows if r.status == "confirmed" and r.direction == "out"]
    annualised = sum(r.annualised_cost for r in confirmed)

    tx_q = db.query(Transaction).filter(
        Transaction.parent_id.is_(None),
        Transaction.excluded_from_reports == False,
        Transaction.internal_transfer == False,
    )
    if account_id:
        tx_q = tx_q.filter(Transaction.account_id == account_id)
    dates = [t.date for t in tx_q.with_entities(Transaction.date).all()]
    data_from = min(dates) if dates else None
    data_to = max(dates) if dates else None
    months = 0.0
    if data_from and data_to:
        months = round(((data_to - data_from).days + 1) / 30.44, 1)

    return RecurringSummary(
        confirmed_monthly_total=round(annualised / 12, 2),
        confirmed_annualised_total=round(annualised, 2),
        suggested_count=sum(1 for r in rows if r.status == "suggested"),
        confirmed_count=sum(1 for r in rows if r.status == "confirmed"),
        dismissed_count=sum(1 for r in rows if r.status == "dismissed"),
        data_from=data_from,
        data_to=data_to,
        months_of_data=months,
    )


def _list_items(db: Session, account_id: Optional[int], status: Optional[str],
                as_of: date) -> list[RecurringPaymentResponse]:
    q = db.query(RecurringPayment)
    if account_id:
        q = q.filter(RecurringPayment.account_id == account_id)
    if status:
        q = q.filter(RecurringPayment.status == status)
    rows = q.all()
    # Suggestions first (biggest annualised first), then confirmed by next
    # expected date, then the rest.
    status_order = {"suggested": 0, "confirmed": 1, "ended": 2, "dismissed": 3}
    rows.sort(key=lambda r: (
        status_order.get(r.status, 4),
        -r.annualised_cost if r.status == "suggested" else 0,
        r.next_expected or date.max,
    ))
    return [_to_response(db, r, as_of) for r in rows]


@router.get("", response_model=RecurringListResponse)
def list_recurring(
    account_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    as_of: Optional[date] = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    as_of = as_of or date.today()
    return RecurringListResponse(
        items=_list_items(db, account_id, status, as_of),
        summary=_summary(db, account_id),
    )


@router.post("/detect", response_model=RecurringDetectResponse)
def run_detection(
    req: RecurringDetectRequest,
    as_of: Optional[date] = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    as_of = as_of or date.today()
    q = db.query(Transaction)
    if req.account_id:
        q = q.filter(Transaction.account_id == req.account_id)
    transactions = q.all()

    detections = detect_recurring(
        transactions,
        include_transfers=req.include_transfers,
        include_income=req.include_income,
    )

    # Feedback learning: match detections to existing rows by exact key,
    # learned alias, fuzzy variant or same merchant — a dismissed payee
    # under a new description variant stays dismissed, a confirmed one
    # auto-links. Variant duplicates from before fuzzy matching merge.
    cache = db.query(RecurringPayment).all()
    new_suggestions = 0
    for det in detections:
        rp, is_new = _find_or_merge(db, det, cache)
        if is_new:
            new_suggestions += 1
            _set_aliases(rp, [a for a in det.aliases if a != det.payee_key])

        # Refresh stats; never reset status, and never overwrite a name or
        # category Nick set himself.
        rp.merchant_name = det.merchant_name or rp.merchant_name
        rp.suggested_category = det.suggested_category or rp.suggested_category
        if not rp.user_edited:
            rp.display_name = det.display_name
            rp.category_id = det.category_id
            rp.tier = det.tier
            if rp.category_id is None and det.suggested_category:
                # Merchant KB suggested a category; adopt it if Nick has
                # a category by that name.
                suggested = _resolve_category(db, det.suggested_category)
                if suggested is not None:
                    rp.category_id = suggested.id
                    rp.tier = rp.tier or suggested.default_tier
        rp.cadence = det.cadence
        rp.payment_type = det.payment_type
        rp.amount_behaviour = det.amount_behaviour
        rp.typical_day = det.typical_day
        rp.typical_weekday = det.typical_weekday
        rp.occurrence_count = det.occurrence_count
        rp.amount_median = det.amount_median
        rp.amount_min = det.amount_min
        rp.amount_max = det.amount_max
        rp.amount_latest = det.amount_latest
        rp.annualised_cost = det.annualised_cost
        rp.confidence = det.confidence
        rp.provisional = det.provisional
        rp.price_rise = det.price_rise
        rp.first_seen = det.first_seen
        rp.last_seen = det.last_seen
        rp.next_expected = det.next_expected

        # Link occurrences (dismissed payments stay unlinked so trends'
        # recurring split never counts them).
        if rp.status != "dismissed":
            for tx_id in det.transaction_ids:
                tx = db.get(Transaction, tx_id)
                if tx is not None:
                    tx.recurring_payment_id = rp.id
            # Learned category propagates to new occurrences.
            if rp.status == "confirmed" or rp.user_edited:
                db.flush()
                _propagate_category(db, rp)

    # Rows not detected this run because every occurrence is now excluded
    # or an internal transfer: keep Nick's status, but zero the stats so
    # confirmed totals don't count money reports are ignoring.
    detected_ids = set()
    for det in detections:
        match = [rp for rp in cache if _row_matches(rp, det)]
        detected_ids.update(rp.id for rp in match)
    for rp in cache:
        if rp.id in detected_ids or rp.status == "dismissed":
            continue
        if req.account_id and rp.account_id != req.account_id:
            continue
        linked = db.query(Transaction).filter(
            Transaction.recurring_payment_id == rp.id).all()
        reportable = [t for t in linked
                      if not t.excluded_from_reports
                      and not t.internal_transfer]
        if linked and len(reportable) < len(linked) and len(reportable) < 2:
            # Exclusions/internal marks left too few occurrences to call
            # this recurring in reports any more.
            rp.occurrence_count = len(reportable)
            rp.annualised_cost = 0.0
            if not reportable:
                rp.amount_median = 0.0
                rp.amount_latest = 0.0
    db.commit()

    return RecurringDetectResponse(
        detected=len(detections),
        new_suggestions=new_suggestions,
        items=_list_items(db, req.account_id, None, as_of),
        summary=_summary(db, req.account_id),
    )


@router.patch("/{recurring_id}", response_model=RecurringPaymentResponse)
def update_recurring(
    recurring_id: int,
    req: RecurringUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rp = db.get(RecurringPayment, recurring_id)
    if rp is None:
        raise HTTPException(status_code=404, detail="Recurring payment not found")
    if req.reset_learned:
        # Undo the learned decision entirely: suggestion again, variant
        # aliases forgotten, name/category back under detection's control.
        rp.status = "suggested"
        rp.user_edited = False
        _set_aliases(rp, [])
        db.commit()
        db.refresh(rp)
        return _to_response(db, rp, date.today())
    if req.status is not None:
        if req.status not in VALID_STATUSES:
            raise HTTPException(status_code=422, detail=f"Invalid status: {req.status}")
        rp.status = req.status
        if req.status == "dismissed":
            # Unlink occurrences so they count as one-offs again.
            db.query(Transaction).filter(
                Transaction.recurring_payment_id == rp.id
            ).update({"recurring_payment_id": None})
    if req.display_name is not None:
        rp.display_name = req.display_name
        rp.user_edited = True
    if req.category_id is not None:
        if db.get(Category, req.category_id) is None:
            raise HTTPException(status_code=404, detail="Category not found")
        rp.category_id = req.category_id
        rp.user_edited = True
    if req.tier is not None:
        rp.tier = req.tier
        rp.user_edited = True

    # Category choice propagates to occurrences that have none yet.
    if rp.category_id and (req.category_id is not None
                           or rp.status == "confirmed"):
        db.flush()
        _propagate_category(db, rp)

    if req.create_rule and rp.status == "confirmed" and rp.category_id:
        existing = (
            db.query(Rule)
            .filter(Rule.match_pattern == rp.payee_key, Rule.match_type == "contains")
            .first()
        )
        if existing is None:
            db.add(Rule(
                match_pattern=rp.payee_key,
                match_type="contains",
                category_id=rp.category_id,
                default_tier=rp.tier,
            ))

    db.commit()
    db.refresh(rp)
    return _to_response(db, rp, date.today())
