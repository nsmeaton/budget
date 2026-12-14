"""Transactions router — CRUD, search, split, bulk actions."""
from datetime import date
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import func, or_

from ..database import get_db
from ..models import Transaction, Account, Category, User
from ..schemas import (
    TransactionCreate, TransactionUpdate, TransactionResponse,
    TransactionSplitChild, BulkCategoriseRequest, TransactionListResponse,
    BulkFlagsRequest, ExcludeMatchingRequest, FlipDirectionRequest,
)
from ..recurring import normalise_payee
from ..transfers import (
    set_excluded, set_internal_manual,
    reset_transfer_decision, apply_transfer_detection,
)
from ..auth import get_current_user

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


def _tx_to_response(tx: Transaction, db: Session) -> TransactionResponse:
    children = []
    if tx.is_split:
        child_txs = db.query(Transaction).filter(Transaction.parent_id == tx.id).all()
        children = [_tx_to_response(c, db) for c in child_txs]
    return TransactionResponse(
        id=tx.id, account_id=tx.account_id,
        account_name=tx.account.account_name if tx.account else "",
        bank_name=tx.account.bank_name if tx.account else "",
        parent_id=tx.parent_id, date=tx.date, description=tx.description,
        amount=tx.amount, balance=tx.balance, direction=tx.direction,
        flow_type=tx.flow_type, income_type=tx.income_type, tier=tx.tier,
        category_id=tx.category_id,
        category_name=tx.category.name if tx.category else "",
        item=tx.item, is_split=tx.is_split, rule_id=tx.rule_id,
        excluded_from_reports=bool(tx.excluded_from_reports),
        internal_transfer=bool(tx.internal_transfer),
        transfer_counterpart_id=tx.transfer_counterpart_id,
        transfer_source=tx.transfer_source,
        transfer_override=tx.transfer_override,
        children=children, created_at=tx.created_at, updated_at=tx.updated_at,
    )


@router.get("", response_model=TransactionListResponse)
def list_transactions(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    account_id: Optional[int] = None,
    category_id: Optional[int] = None,
    tier: Optional[str] = None,
    flow_type: Optional[str] = None,
    direction: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    search: Optional[str] = None,
    uncategorised_only: bool = False,
    # all | reportable | excluded | internal
    report_status: Optional[str] = Query(
        None, regex="^(all|reportable|excluded|internal)$"),
    sort_by: Optional[str] = Query(None, regex="^(date|description|amount|tier|category_name)$"),
    sort_dir: Optional[str] = Query("desc", regex="^(asc|desc)$"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = db.query(Transaction).filter(
        Transaction.parent_id.is_(None),  # Hide split children in main list
        Transaction.is_split == False,     # Hide split parents too — show children instead
    )

    # Actually: show split children (they replace the parent), hide parents
    q = db.query(Transaction).filter(
        Transaction.is_split == False,  # not a split parent
    )
    # But also include children of splits
    split_parent_ids = db.query(Transaction.id).filter(Transaction.is_split == True).subquery()
    q = db.query(Transaction).filter(
        or_(
            # Normal transactions (not split parent, no parent)
            (Transaction.is_split == False) & (Transaction.parent_id.is_(None)),
            # Split children
            Transaction.parent_id.in_(db.query(Transaction.id).filter(Transaction.is_split == True))
        )
    )

    if account_id:
        q = q.filter(Transaction.account_id == account_id)
    if category_id:
        q = q.filter(Transaction.category_id == category_id)
    if tier:
        q = q.filter(Transaction.tier == tier)
    if flow_type:
        q = q.filter(Transaction.flow_type == flow_type)
    if direction:
        q = q.filter(Transaction.direction == direction)
    if date_from:
        q = q.filter(Transaction.date >= date_from)
    if date_to:
        q = q.filter(Transaction.date <= date_to)
    if search:
        search_term = f"%{search}%"
        q = q.filter(or_(
            Transaction.description.ilike(search_term),
            Transaction.item.ilike(search_term),
        ))
    if uncategorised_only:
        q = q.filter(Transaction.category_id.is_(None))
    if report_status == "excluded":
        q = q.filter(Transaction.excluded_from_reports == True)
    elif report_status == "internal":
        q = q.filter(Transaction.internal_transfer == True)
    elif report_status == "reportable":
        q = q.filter(
            Transaction.excluded_from_reports == False,
            Transaction.internal_transfer == False,
        )

    total = q.count()

    # Dynamic sorting
    sort_column_map = {
        'date': Transaction.date,
        'description': Transaction.description,
        'amount': Transaction.amount,
        'tier': Transaction.tier,
    }
    sort_col = sort_column_map.get(sort_by or 'date', Transaction.date)
    if sort_dir == 'asc':
        q = q.order_by(sort_col.asc(), Transaction.id.asc())
    else:
        q = q.order_by(sort_col.desc(), Transaction.id.desc())

    txs = q.offset(
        (page - 1) * page_size
    ).limit(page_size).all()

    return TransactionListResponse(
        items=[_tx_to_response(tx, db) for tx in txs],
        total=total, page=page, page_size=page_size,
    )



@router.post("/bulk-flags")
def bulk_flags(req: BulkFlagsRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Bulk exclude/include and/or mark/unmark internal transfers.

    Internal-transfer changes are Nick's manual decision: persisted in
    transfer_override so auto-detection never overrides them.
    """
    updated = 0
    for tx_id in req.transaction_ids:
        tx = db.get(Transaction, tx_id)
        if tx is None:
            continue
        if req.excluded_from_reports is not None:
            set_excluded(db, tx, req.excluded_from_reports)
        if req.internal_transfer is not None:
            set_internal_manual(db, tx, req.internal_transfer)
        updated += 1
    db.commit()
    return {"updated": updated}


@router.post("/flip-direction")
def flip_direction(req: FlipDirectionRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Flip money in <-> money out for one or many transactions.

    For correcting a mis-parsed import direction after the fact (e.g.
    salary read as money out). Behaviour choices:

    - Split families flip as a unit: selecting a split parent flips it
      and all children; selecting a child flips the whole family, so
      children always keep the parent's sign and still sum to it.
    - Internal transfers: a flipped leg breaks its pair, so transfer
      flags/overrides on flipped rows *and their counterparts* are
      reset and auto-detection re-runs. Flipping both legs of a pair
      in one batch therefore re-pairs them; a lone flipped leg comes
      back unmarked unless it still looks one-sided internal.
    - Recurring links are dropped on flipped rows (direction is part
      of a recurring payment's identity, so the link would be stale).
      Re-run detection on the Recurring page to relink under the
      corrected direction; the count is returned so the UI can say so.
    - flow_type income<->spending swaps with direction; "transfer"
      is left alone. income_type is cleared when a row becomes money
      out. Tier/category are untouched.
    """
    if not req.transaction_ids:
        raise HTTPException(status_code=400, detail="No transaction IDs provided")

    # Expand the selection to whole split families, de-duplicated.
    rows: dict[int, Transaction] = {}
    for tx_id in req.transaction_ids:
        tx = db.get(Transaction, tx_id)
        if tx is None:
            continue
        root = db.get(Transaction, tx.parent_id) if tx.parent_id else tx
        if root is None:
            root = tx
        rows[root.id] = root
        if root.is_split:
            for child in db.query(Transaction).filter(
                    Transaction.parent_id == root.id).all():
                rows[child.id] = child
    if not rows:
        raise HTTPException(status_code=404, detail="No transactions found")

    # Break transfer pairings involving flipped rows (counterparts too)
    # before amounts change; detection re-decides afterwards.
    for tx in list(rows.values()):
        if tx.parent_id is None and (
                tx.internal_transfer or tx.transfer_counterpart_id
                or tx.transfer_override):
            reset_transfer_decision(db, tx)

    recurring_unlinked = 0
    for tx in rows.values():
        tx.amount = -tx.amount
        if tx.amount > 0:
            tx.direction = "in"
        elif tx.amount < 0:
            tx.direction = "out"
        else:  # zero amount: direction is the only thing to flip
            tx.direction = "in" if tx.direction == "out" else "out"
        if tx.flow_type == "income" and tx.direction == "out":
            tx.flow_type = "spending"
        elif tx.flow_type == "spending" and tx.direction == "in":
            tx.flow_type = "income"
        if tx.direction == "out":
            tx.income_type = None
        if tx.recurring_payment_id is not None:
            tx.recurring_payment_id = None
            recurring_unlinked += 1
    db.flush()

    transfer_result = apply_transfer_detection(db)
    db.commit()
    return {
        "flipped": len(rows),
        "recurring_unlinked": recurring_unlinked,
        "transfers": transfer_result,
    }


@router.post("/exclude-matching")
def exclude_matching(req: ExcludeMatchingRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Exclude/include every transaction from the same payee as one given
    (normalised-payee match, so description variants count too)."""
    anchor = db.get(Transaction, req.transaction_id)
    if anchor is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    payee_key = normalise_payee(anchor.description)
    q = db.query(Transaction).filter(Transaction.parent_id.is_(None))
    if req.same_account_only:
        q = q.filter(Transaction.account_id == anchor.account_id)
    updated = 0
    for tx in q.all():
        if normalise_payee(tx.description) == payee_key:
            set_excluded(db, tx, req.excluded)
            updated += 1
    db.commit()
    return {"updated": updated, "payee": payee_key}


@router.get("/{tx_id}", response_model=TransactionResponse)
def get_transaction(tx_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    tx = db.query(Transaction).get(tx_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return _tx_to_response(tx, db)


@router.put("/{tx_id}", response_model=TransactionResponse)
def update_transaction(tx_id: int, req: TransactionUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    tx = db.query(Transaction).get(tx_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")
    data = req.model_dump(exclude_unset=True)
    excluded = data.pop("excluded_from_reports", None)
    internal = data.pop("internal_transfer", None)
    for field, value in data.items():
        setattr(tx, field, value)
    if excluded is not None:
        set_excluded(db, tx, excluded)
    if internal is not None:
        set_internal_manual(db, tx, internal)
    db.commit()
    db.refresh(tx)
    return _tx_to_response(tx, db)


@router.delete("/{tx_id}")
def delete_transaction(tx_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    tx = db.query(Transaction).get(tx_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")
    # If deleting a split child, check if parent has other children
    if tx.parent_id:
        siblings = db.query(Transaction).filter(
            Transaction.parent_id == tx.parent_id, Transaction.id != tx.id
        ).count()
        if siblings == 0:
            # Unsplit the parent
            parent = db.query(Transaction).get(tx.parent_id)
            if parent:
                parent.is_split = False
    db.delete(tx)
    db.commit()
    return {"message": "Transaction deleted"}


@router.post("/{tx_id}/split", response_model=TransactionResponse)
def split_transaction(tx_id: int, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Split a transaction into multiple child entries."""
    tx = db.query(Transaction).get(tx_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")
    if tx.is_split:
        raise HTTPException(status_code=400, detail="Transaction is already split")
    if tx.parent_id:
        raise HTTPException(status_code=400, detail="Cannot split a child transaction")

    children_data = body.get("children", [])
    if len(children_data) < 2:
        raise HTTPException(status_code=400, detail="Need at least 2 children to split")

    # Validate children sum to parent amount (compare absolute values)
    child_sum = sum(c.get("amount", 0) for c in children_data)
    if abs(child_sum - abs(tx.amount)) > 0.01:
        raise HTTPException(
            status_code=400,
            detail=f"Children sum ({child_sum}) must equal parent amount ({abs(tx.amount)})"
        )

    tx.is_split = True
    for child_data in children_data:
        # Make child amount match parent's sign
        child_amount = child_data.get("amount", 0)
        if tx.amount < 0:
            child_amount = -abs(child_amount)

        child = Transaction(
            account_id=tx.account_id,
            parent_id=tx.id,
            date=tx.date,
            description=child_data.get("description") or tx.description,
            amount=child_amount,
            balance=None,
            direction=tx.direction,
            flow_type=child_data.get("flow_type") or tx.flow_type,
            income_type=child_data.get("income_type"),
            tier=child_data.get("tier"),
            category_id=child_data.get("category_id"),
            item=child_data.get("item"),
            excluded_from_reports=bool(tx.excluded_from_reports),
            internal_transfer=bool(tx.internal_transfer),
            source_file_id=tx.source_file_id,
        )
        db.add(child)

    db.commit()
    db.refresh(tx)
    return _tx_to_response(tx, db)


@router.post("/bulk-categorise")
def bulk_categorise(req: BulkCategoriseRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Assign category and tier to multiple transactions at once."""
    cat = db.query(Category).get(req.category_id)
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")

    updated = 0
    for tx_id in req.transaction_ids:
        tx = db.query(Transaction).get(tx_id)
        if tx:
            tx.category_id = req.category_id
            if req.tier:
                tx.tier = req.tier
            elif cat.default_tier:
                tx.tier = cat.default_tier
            updated += 1

    db.commit()
    return {"updated": updated}


@router.post("/bulk-delete")
def bulk_delete(req: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Delete multiple transactions at once."""
    tx_ids = req.get("transaction_ids", [])
    if not tx_ids:
        raise HTTPException(status_code=400, detail="No transaction IDs provided")

    deleted = 0
    for tx_id in tx_ids:
        tx = db.query(Transaction).get(tx_id)
        if tx:
            # Handle split children
            if tx.parent_id:
                siblings = db.query(Transaction).filter(
                    Transaction.parent_id == tx.parent_id, Transaction.id != tx.id
                ).count()
                if siblings == 0:
                    parent = db.query(Transaction).get(tx.parent_id)
                    if parent:
                        parent.is_split = False
            db.delete(tx)
            deleted += 1

    db.commit()
    return {"deleted": deleted}
