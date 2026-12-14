"""CSV Import router — upload, preview, map columns, detect duplicates, auto-categorise."""
import csv
import io
from datetime import datetime, date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from sqlalchemy.orm import Session
from sqlalchemy import and_

from ..database import get_db
from ..models import Transaction, Account, BankProfile, UploadedFile, Rule, User
from ..schemas import (
    CSVPreviewResponse, ImportMappingRequest, ImportResult,
    ImportConfirmRequest, DuplicateCandidate, StatementPreviewRow,
)
from ..pdf_statement import parse_pdf_statement
from ..auth import get_current_user
from ..transfers import apply_transfer_detection
from .rules import apply_rules

router = APIRouter(prefix="/api/import", tags=["import"])

# Temporary storage for import sessions (in production, use Redis or DB)
_import_sessions: dict = {}

DATE_FORMATS = {
    "DD/MM/YYYY": "%d/%m/%Y",
    "DD-MM-YYYY": "%d-%m-%Y",
    "YYYY-MM-DD": "%Y-%m-%d",
    "MM/DD/YYYY": "%m/%d/%Y",
    "DD/MM/YY": "%d/%m/%y",
    "DD Mon YYYY": "%d %b %Y",
}


def parse_date(date_str: str, fmt: str) -> Optional[date]:
    """Parse a date string using the configured format."""
    py_fmt = DATE_FORMATS.get(fmt, fmt)
    try:
        return datetime.strptime(date_str.strip(), py_fmt).date()
    except (ValueError, AttributeError):
        return None


def parse_amount(value: str) -> Optional[float]:
    """Parse an amount string, handling £ signs and commas."""
    if not value:
        return None
    cleaned = value.strip().replace("£", "").replace(",", "").replace(" ", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


# Cell values that mark a row as the real header row. Some banks (Co-op)
# put a title line above the headers and a footer line below the data;
# without detection the preview treats the title as the header row, which
# leaves the mapping dropdowns with a single column.
HEADER_CELLS = {
    "date", "transaction date", "description", "details", "type",
    "money in", "money out", "paid in", "paid out", "amount", "value",
    "debit", "credit", "balance",
}


def detect_header_row(rows: list, max_scan: int = 10) -> Optional[int]:
    """Index of the first row that looks like a header row, or None.

    A row qualifies when at least two of its cells are known header names.
    Title/preamble lines are single free-text cells, so they never match.
    """
    for idx, row in enumerate(rows[:max_scan]):
        cells = {c.strip().strip(":").lower() for c in row}
        if len(cells & HEADER_CELLS) >= 2:
            return idx
    return None


def _is_pdf(filename: Optional[str], content: bytes) -> bool:
    return (filename or "").lower().endswith(".pdf") or content[:5] == b"%PDF-"


@router.post("/preview", response_model=CSVPreviewResponse)
async def preview_csv(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
):
    """Upload a CSV (first 5 rows for column mapping) or a PDF bank
    statement (fully parsed preview; mapping step is skipped)."""
    content = await file.read()
    if _is_pdf(file.filename, content):
        try:
            parsed = parse_pdf_statement(content)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return CSVPreviewResponse(
            total_rows=len(parsed.transactions),
            file_type="pdf",
            pdf_rows=[
                StatementPreviewRow(
                    date=str(tx.date), description=tx.description,
                    amount=tx.amount, balance=tx.balance,
                )
                for tx in parsed.transactions
            ],
            warnings=parsed.warnings,
            unparsed_lines=len(parsed.unparsed_lines),
        )
    text = content.decode("utf-8-sig")  # Handle BOM
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)

    if not rows:
        raise HTTPException(status_code=400, detail="CSV is empty")

    header_idx = detect_header_row(rows)
    if header_idx is None:
        header_idx = 0
    headers = rows[header_idx]
    preview_rows = rows[header_idx + 1:header_idx + 6]
    total = len(rows) - header_idx - 1  # Exclude preamble and header

    # Store the full content for later import
    session_id = str(id(content))
    _import_sessions[session_id] = {
        "content": text,
        "filename": file.filename,
        "raw_bytes": content,
    }

    return CSVPreviewResponse(
        headers=headers,
        rows=preview_rows,
        total_rows=total,
    )



def _import_rows(db, account_id, parsed_rows, filename, raw_bytes,
                 warnings=None, unparsed_lines=0, total_rows=None):
    """Shared import core for CSV and PDF: store encrypted source file,
    skip duplicates, apply categorisation rules, run transfer detection.
    parsed_rows: [{date, description, amount (signed), balance}]."""
    from cryptography.fernet import Fernet
    import os
    key = os.environ.get("BUDGET_ENCRYPTION_KEY")
    if not key:
        key = Fernet.generate_key().decode()
        os.environ["BUDGET_ENCRYPTION_KEY"] = key
    fernet = Fernet(key.encode() if isinstance(key, str) else key)
    uploaded_file = UploadedFile(
        account_id=account_id,
        filename=filename or "import.csv",
        encrypted_data=fernet.encrypt(raw_bytes),
        transaction_count=0,
    )
    db.add(uploaded_file)
    db.flush()

    imported = auto_categorised = needs_review = 0
    duplicates = []
    uncategorised_ids = []

    for row_idx, row in enumerate(parsed_rows):
        tx_date, description, amount = row["date"], row["description"], row["amount"]
        balance = row.get("balance")
        direction = "in" if amount > 0 else "out"

        existing = db.query(Transaction).filter(
            Transaction.account_id == account_id,
            Transaction.date == tx_date,
            Transaction.description == description,
            Transaction.amount == amount,
        ).first()
        if existing:
            duplicates.append(DuplicateCandidate(
                csv_row=row_idx,
                date=str(tx_date),
                description=description,
                amount=amount,
                existing_id=existing.id,
                existing_date=str(existing.date),
                existing_description=existing.description,
                existing_amount=existing.amount,
            ))
            continue

        matching_rules = apply_rules(db, description)
        category_id = tier = rule_id = None
        flow_type = "spending" if direction == "out" else "income"
        if len(matching_rules) == 1:
            rule = matching_rules[0]
            category_id, tier, rule_id = rule.category_id, rule.default_tier, rule.id
            auto_categorised += 1
        else:
            # Zero or conflicting rules — leave for review.
            needs_review += 1

        tx = Transaction(
            account_id=account_id,
            date=tx_date,
            description=description,
            amount=amount,
            balance=balance,
            direction=direction,
            flow_type=flow_type,
            tier=tier,
            category_id=category_id,
            rule_id=rule_id,
            source_file_id=uploaded_file.id,
        )
        db.add(tx)
        db.flush()
        if not category_id:
            uncategorised_ids.append(tx.id)
        imported += 1

    uploaded_file.transaction_count = imported
    db.flush()
    # New legs may complete internal-transfer pairs (or be one-sided
    # transfers themselves) — mark them null straight away. Manual
    # overrides from earlier reviews are preserved.
    transfer_result = apply_transfer_detection(db)
    db.commit()

    return ImportResult(
        total_rows=total_rows if total_rows is not None else len(parsed_rows),
        imported=imported,
        auto_categorised=auto_categorised,
        needs_review=needs_review,
        duplicates_flagged=len(duplicates),
        duplicate_candidates=duplicates,
        uncategorised_ids=uncategorised_ids,
        internal_transfers_detected=transfer_result["marked"],
        warnings=warnings or [],
        unparsed_lines=unparsed_lines,
    )


@router.post("/process")
async def process_import(
    file: UploadFile = File(...),
    account_id: int = Form(...),
    date_column: Optional[int] = Form(None),
    description_column: Optional[int] = Form(None),
    amount_column: Optional[int] = Form(None),
    debit_column: Optional[int] = Form(None),
    credit_column: Optional[int] = Form(None),
    balance_column: Optional[int] = Form(None),
    date_format: str = Form("DD/MM/YYYY"),
    has_header: bool = Form(True),
    save_profile: bool = Form(True),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Process CSV import with column mapping. Detects duplicates and applies rules."""
    # Build a request-like object for compatibility
    class Req:
        pass
    req = Req()
    req.account_id = account_id
    req.date_column = date_column
    req.description_column = description_column
    req.amount_column = amount_column
    req.debit_column = debit_column
    req.credit_column = credit_column
    req.balance_column = balance_column
    req.date_format = date_format
    req.has_header = has_header
    req.save_profile = save_profile

    content = await file.read()
    raw_bytes = content
    filename = file.filename
    text = None if _is_pdf(filename, content) else content.decode("utf-8-sig")

    # Verify account exists
    account = db.query(Account).get(req.account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    # PDF statement: pre-parsed, no column mapping, no bank profile.
    if _is_pdf(filename, raw_bytes):
        try:
            parsed = parse_pdf_statement(raw_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not parsed.transactions:
            raise HTTPException(
                status_code=400,
                detail=" ".join(parsed.warnings) or
                "No transactions could be parsed from this PDF.",
            )
        return _import_rows(
            db, req.account_id,
            [{"date": tx.date, "description": tx.description,
              "amount": tx.amount, "balance": tx.balance}
             for tx in parsed.transactions],
            filename, raw_bytes,
            warnings=parsed.warnings,
            unparsed_lines=len(parsed.unparsed_lines),
        )

    if req.date_column is None or req.description_column is None:
        raise HTTPException(
            status_code=400,
            detail="Column mapping is required for CSV import",
        )

    # Save bank profile if requested
    if req.save_profile:
        existing_profile = db.query(BankProfile).filter(
            BankProfile.account_id == req.account_id
        ).first()
        if existing_profile:
            existing_profile.date_column = req.date_column
            existing_profile.description_column = req.description_column
            existing_profile.amount_column = req.amount_column
            existing_profile.debit_column = req.debit_column
            existing_profile.credit_column = req.credit_column
            existing_profile.balance_column = req.balance_column
            existing_profile.date_format = req.date_format
            existing_profile.has_header = req.has_header
        else:
            profile = BankProfile(
                account_id=req.account_id,
                date_column=req.date_column,
                description_column=req.description_column,
                amount_column=req.amount_column,
                debit_column=req.debit_column,
                credit_column=req.credit_column,
                balance_column=req.balance_column,
                date_format=req.date_format,
                has_header=req.has_header,
            )
            db.add(profile)

    # Parse CSV
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if req.has_header and rows:
        # Skip any preamble (e.g. a bank title line) plus the header row.
        # Footer lines below the data need no handling: their date cell
        # doesn't parse, so the row loop skips them.
        header_idx = detect_header_row(rows)
        rows = rows[(header_idx if header_idx is not None else 0) + 1:]

    parsed_rows = []
    for row in rows:
        if not row or all(c.strip() == "" for c in row):
            continue
        try:
            date_str = row[req.date_column].strip()
            description = row[req.description_column].strip()
        except IndexError:
            continue
        tx_date = parse_date(date_str, req.date_format)
        if not tx_date or not description:
            continue
        amount = None
        if req.amount_column is not None:
            amount = parse_amount(row[req.amount_column] if req.amount_column < len(row) else "")
        elif req.debit_column is not None and req.credit_column is not None:
            debit = parse_amount(row[req.debit_column] if req.debit_column < len(row) else "")
            credit = parse_amount(row[req.credit_column] if req.credit_column < len(row) else "")
            if credit and credit > 0:
                amount = credit
            elif debit and debit > 0:
                amount = -debit
            elif debit:
                amount = debit
        if amount is None:
            continue
        balance = None
        if req.balance_column is not None and req.balance_column < len(row):
            balance = parse_amount(row[req.balance_column])
        parsed_rows.append({
            "date": tx_date, "description": description,
            "amount": amount, "balance": balance,
        })

    return _import_rows(db, req.account_id, parsed_rows, filename,
                        raw_bytes, total_rows=len(rows))


@router.post("/confirm")
async def confirm_import(
    req: ImportConfirmRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Confirm import — duplicates were already skipped during processing.
    This endpoint exists so the frontend wizard can proceed past the duplicates step."""
    return {"status": "ok", "skipped": len(req.skip_row_indices)}
