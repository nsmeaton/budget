"""Internal transfers router — detection, review list, manual override.

Auto-detection marks matched pairs + strong one-sided legs; Nick reviews
them here and can unmark (persisted, detection won't re-pair) or reset a
decision entirely. Manual marking also lives here and on the transactions
bulk-flags endpoint.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Transaction, User
from ..schemas import (
    TransferDetectRequest, TransferDetectResponse, TransferLeg,
    TransferListResponse, TransferMarkRequest, TransferReviewItem,
    TransferSummary,
)
from ..transfers import (
    apply_transfer_detection, reset_transfer_decision,
    set_internal_manual, transfer_review_items,
)
from ..auth import get_current_user

router = APIRouter(prefix="/api/transfers", tags=["transfers"])


def _leg(tx) -> TransferLeg | None:
    if tx is None:
        return None
    return TransferLeg(
        transaction_id=tx.id, date=tx.date, description=tx.description,
        amount=tx.amount, account_id=tx.account_id,
        account_name=tx.account.account_name if tx.account else "",
        bank_name=tx.account.bank_name if tx.account else "",
    )


def _list_response(db: Session) -> TransferListResponse:
    items = []
    summary = TransferSummary()
    for item in transfer_review_items(db):
        items.append(TransferReviewItem(
            id=item["id"], amount=item["amount"], source=item["source"],
            out_transaction=_leg(item["out_transaction"]),
            in_transaction=_leg(item["in_transaction"]),
        ))
        if item["out_transaction"] is not None \
                and item["in_transaction"] is not None:
            summary.pair_count += 1
        else:
            summary.one_sided_count += 1
        if item["source"] == "manual":
            summary.manual_count += 1
    summary.total_marked = db.query(Transaction).filter(
        Transaction.internal_transfer == True,  # noqa: E712
        Transaction.parent_id.is_(None),
    ).count()
    return TransferListResponse(items=items, summary=summary)


@router.get("", response_model=TransferListResponse)
def list_transfers(db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    return _list_response(db)


@router.post("/detect", response_model=TransferDetectResponse)
def detect_transfers(req: TransferDetectRequest,
                     db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)):
    result = apply_transfer_detection(db, window_days=req.window_days)
    db.commit()
    listing = _list_response(db)
    return TransferDetectResponse(
        items=listing.items, summary=listing.summary,
        pairs_detected=result["pairs"],
        one_sided_detected=result["one_sided"],
        window_days=result["window_days"],
    )


def _get_tx(db: Session, tx_id: int) -> Transaction:
    tx = db.get(Transaction, tx_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return tx


@router.post("/{tx_id}/mark", response_model=TransferListResponse)
def mark_internal(tx_id: int, req: TransferMarkRequest,
                  db: Session = Depends(get_db),
                  user: User = Depends(get_current_user)):
    tx = _get_tx(db, tx_id)
    counterpart = _get_tx(db, req.counterpart_id) \
        if req.counterpart_id else None
    set_internal_manual(db, tx, True, counterpart=counterpart)
    db.commit()
    return _list_response(db)


@router.post("/{tx_id}/unmark", response_model=TransferListResponse)
def unmark_internal(tx_id: int, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    """Not an internal transfer — unmarks the pair, persisted."""
    tx = _get_tx(db, tx_id)
    set_internal_manual(db, tx, False)
    db.commit()
    return _list_response(db)


@router.post("/{tx_id}/reset", response_model=TransferListResponse)
def reset_decision(tx_id: int, db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    """Forget the manual override; next detection run re-decides."""
    tx = _get_tx(db, tx_id)
    reset_transfer_decision(db, tx)
    db.commit()
    return _list_response(db)
