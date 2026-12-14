"""Import router — multi-file CSV/PDF upload, preview, map columns,
detect duplicates, auto-categorise.

One batch = many files (dozens of 25-transaction Co-op PDF statements,
CSVs, or a mix) for one account: one combined preview, one duplicates
step (against the DB and within the batch), one commit, transfer
detection once at the end. A file that fails to parse is reported and
excluded, never fatal to the batch.
"""
import csv
import io
from datetime import datetime, date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Transaction, Account, BankProfile, UploadedFile, Rule, User
from ..schemas import (
    CSVPreviewResponse, ImportFilePreview, ImportFileResult,
    ImportMappingRequest, ImportResult,
    ImportConfirmRequest, DuplicateCandidate, StatementPreviewRow,
)
from ..pdf_statement import parse_pdf_statement
from ..auth import get_current_user
from ..transfers import apply_transfer_detection
from .rules import apply_rules

router = APIRouter(prefix="/api/import", tags=["import"])

# Temporary storage for import sessions (in production, use Redis or DB)
_import_sessions: dict = {}

# Dozens of small statement PDFs must pass comfortably.
MAX_IMPORT_FILES = 150
MAX_IMPORT_TOTAL_BYTES = 50 * 1024 * 1024  # 50 MB across the batch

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


async def _read_uploads(file, files):
    """Normalise legacy single `file` + multi `files` into [(name, bytes)],
    enforcing batch limits with a clear message."""
    uploads = []
    if file is not None:
        uploads.append(file)
    if files:
        uploads.extend(files)
    uploads = [u for u in uploads if u is not None and u.filename]
    if not uploads:
        raise HTTPException(status_code=400, detail="No files uploaded")
    if len(uploads) > MAX_IMPORT_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"Too many files: {len(uploads)} uploaded, "
                   f"limit is {MAX_IMPORT_FILES} per import. "
                   "Split them into smaller batches.",
        )
    contents = []
    total = 0
    for upload in uploads:
        content = await upload.read()
        total += len(content)
        if total > MAX_IMPORT_TOTAL_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"Files too large: over "
                       f"{MAX_IMPORT_TOTAL_BYTES // (1024 * 1024)} MB total "
                       f"per import. Split them into smaller batches.",
            )
        contents.append((upload.filename, content))
    return contents


def _csv_rows(content: bytes):
    """Decode a CSV upload into (headers, data_rows) or raise ValueError."""
    try:
        text = content.decode("utf-8-sig")  # Handle BOM
    except UnicodeDecodeError:
        raise ValueError("Could not read this file as a CSV (not UTF-8 text).")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ValueError("CSV is empty")
    header_idx = detect_header_row(rows)
    if header_idx is None:
        header_idx = 0
    return rows[header_idx], rows[header_idx + 1:]


def _csv_date_range(headers, data_rows):
    """Best-effort date range for a CSV preview summary (mapping not yet
    chosen, so guess the date column from its header name)."""
    date_col = None
    for i, h in enumerate(headers):
        if h.strip().lower() in ("date", "transaction date"):
            date_col = i
            break
    if date_col is None:
        return None, None
    dates = []
    for row in data_rows:
        if date_col >= len(row):
            continue
        for fmt in DATE_FORMATS:
            parsed = parse_date(row[date_col], fmt)
            if parsed:
                dates.append(parsed)
                break
    if not dates:
        return None, None
    return str(min(dates)), str(max(dates))


@router.post("/preview", response_model=CSVPreviewResponse)
async def preview_csv(
    file: Optional[UploadFile] = File(None),
    files: Optional[List[UploadFile]] = File(None),
    user: User = Depends(get_current_user),
):
    """Upload CSVs and/or PDF statements (one or many, mixed allowed).

    Returns one combined preview: per-file summaries (rows, date range,
    warnings, or the parse error that excluded the file), the combined
    parsed rows for PDFs, and headers/sample rows from the first CSV for
    column mapping (the mapping then applies to every CSV in the batch).
    """
    contents = await _read_uploads(file, files)

    file_previews = []
    pdf_rows = []
    warnings = []
    unparsed_total = 0
    total_rows = 0
    headers, sample_rows = [], []
    has_csv = has_pdf = False

    for filename, content in contents:
        if _is_pdf(filename, content):
            has_pdf = True
            try:
                parsed = parse_pdf_statement(content)
            except Exception as exc:
                # Any parse failure excludes this file with a readable
                # reason — never 500 the whole batch.
                file_previews.append(ImportFilePreview(
                    filename=filename, file_type="pdf",
                    error=f"Could not parse this PDF: {exc}"))
                continue
            if not parsed.transactions:
                reason = " ".join(parsed.warnings) or \
                    "No transactions could be parsed from this PDF."
                file_previews.append(ImportFilePreview(
                    filename=filename, file_type="pdf",
                    warnings=parsed.warnings,
                    unparsed_lines=len(parsed.unparsed_lines),
                    error=reason))
                continue
            dates = [tx.date for tx in parsed.transactions]
            file_previews.append(ImportFilePreview(
                filename=filename, file_type="pdf",
                total_rows=len(parsed.transactions),
                date_from=str(min(dates)), date_to=str(max(dates)),
                warnings=parsed.warnings,
                unparsed_lines=len(parsed.unparsed_lines)))
            base_index = len(pdf_rows)
            pdf_rows.extend(
                StatementPreviewRow(
                    date=str(tx.date), description=tx.description,
                    amount=tx.amount, balance=tx.balance,
                    source_file=filename,
                    row_index=base_index + i,
                    direction_uncertain=tx.direction_uncertain)
                for i, tx in enumerate(parsed.transactions)
            )
            warnings.extend(f"{filename}: {w}" for w in parsed.warnings)
            unparsed_total += len(parsed.unparsed_lines)
            total_rows += len(parsed.transactions)
        else:
            has_csv = True
            try:
                file_headers, data_rows = _csv_rows(content)
            except Exception as exc:
                file_previews.append(ImportFilePreview(
                    filename=filename, file_type="csv", error=str(exc)))
                continue
            date_from, date_to = _csv_date_range(file_headers, data_rows)
            file_previews.append(ImportFilePreview(
                filename=filename, file_type="csv",
                total_rows=len(data_rows),
                date_from=date_from, date_to=date_to))
            if not headers:
                headers, sample_rows = file_headers, data_rows[:5]
            total_rows += len(data_rows)

    if all(f.error for f in file_previews):
        reasons = "; ".join(f"{f.filename}: {f.error}"
                            for f in file_previews)
        raise HTTPException(status_code=400, detail=reasons)

    file_type = "mixed" if (has_csv and has_pdf) else ("pdf" if has_pdf else "csv")
    return CSVPreviewResponse(
        headers=headers,
        rows=sample_rows,
        total_rows=total_rows,
        file_type=file_type,
        pdf_rows=pdf_rows,
        warnings=warnings,
        unparsed_lines=unparsed_total,
        files=file_previews,
    )


def _import_batch(db, account_id, batches):
    """Shared import core for CSV and PDF, one file or many.

    batches: [{filename, file_type, raw_bytes, rows, warnings,
               unparsed_lines, error}] where rows are
    [{date, description, amount (signed), balance}]. Files with an
    error are reported and skipped. Duplicates are detected against
    the DB and within the batch (a row identical to one imported
    earlier in the same batch — overlapping statements, same file
    twice — is flagged, not re-imported). One commit; transfer
    detection runs once at the end.
    """
    from cryptography.fernet import Fernet
    import os
    key = os.environ.get("BUDGET_ENCRYPTION_KEY")
    if not key:
        key = Fernet.generate_key().decode()
        os.environ["BUDGET_ENCRYPTION_KEY"] = key
    fernet = Fernet(key.encode() if isinstance(key, str) else key)

    imported = auto_categorised = needs_review = 0
    duplicates = []
    uncategorised_ids = []
    warnings = []
    unparsed_total = 0
    total_rows = 0
    file_results = []
    # (date, description, amount) -> transaction id, for rows imported
    # earlier in this batch. The DB query below would also find them
    # (each insert is flushed), but the explicit set keeps within-batch
    # dedupe obvious and independent of flush behaviour.
    seen_in_batch = {}

    row_idx = 0
    for batch in batches:
        result = ImportFileResult(
            filename=batch["filename"], file_type=batch["file_type"],
            warnings=batch.get("warnings") or [],
            unparsed_lines=batch.get("unparsed_lines") or 0,
            error=batch.get("error"))
        file_results.append(result)
        warnings.extend(f"{batch['filename']}: {w}"
                        for w in result.warnings)
        unparsed_total += result.unparsed_lines
        if batch.get("error"):
            continue

        uploaded_file = UploadedFile(
            account_id=account_id,
            filename=batch["filename"] or "import.csv",
            encrypted_data=fernet.encrypt(batch["raw_bytes"]),
            transaction_count=0,
        )
        db.add(uploaded_file)
        db.flush()

        result.total_rows = batch.get("total_rows", len(batch["rows"]))
        total_rows += result.total_rows
        file_imported = 0

        for row in batch["rows"]:
            tx_date = row["date"]
            description = row["description"]
            amount = row["amount"]
            balance = row.get("balance")
            direction = "in" if amount > 0 else "out"
            key_tuple = (tx_date, description, amount)

            existing_id = seen_in_batch.get(key_tuple)
            if existing_id is None:
                existing = db.query(Transaction).filter(
                    Transaction.account_id == account_id,
                    Transaction.date == tx_date,
                    Transaction.description == description,
                    Transaction.amount == amount,
                ).first()
                existing_id = existing.id if existing else None
            if existing_id is not None:
                duplicates.append(DuplicateCandidate(
                    csv_row=row_idx,
                    date=str(tx_date),
                    description=description,
                    amount=amount,
                    existing_id=existing_id,
                    existing_date=str(tx_date),
                    existing_description=description,
                    existing_amount=amount,
                    source_file=batch["filename"],
                ))
                result.duplicates_flagged += 1
                row_idx += 1
                continue

            matching_rules = apply_rules(db, description)
            category_id = tier = rule_id = None
            flow_type = "spending" if direction == "out" else "income"
            if len(matching_rules) == 1:
                rule = matching_rules[0]
                category_id, tier, rule_id = \
                    rule.category_id, rule.default_tier, rule.id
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
            seen_in_batch[key_tuple] = tx.id
            if not category_id:
                uncategorised_ids.append(tx.id)
            imported += 1
            file_imported += 1
            row_idx += 1

        result.imported = file_imported
        uploaded_file.transaction_count = file_imported
        db.flush()

    # New legs may complete internal-transfer pairs (or be one-sided
    # transfers themselves) — mark them null straight away. Manual
    # overrides from earlier reviews are preserved.
    transfer_result = apply_transfer_detection(db)
    db.commit()

    return ImportResult(
        total_rows=total_rows,
        imported=imported,
        auto_categorised=auto_categorised,
        needs_review=needs_review,
        duplicates_flagged=len(duplicates),
        duplicate_candidates=duplicates,
        uncategorised_ids=uncategorised_ids,
        internal_transfers_detected=transfer_result["marked"],
        warnings=warnings,
        unparsed_lines=unparsed_total,
        files=file_results,
    )


def _import_rows(db, account_id, parsed_rows, filename, raw_bytes,
                 warnings=None, unparsed_lines=0, total_rows=None):
    """Single-file wrapper around _import_batch (kept for callers/tests)."""
    return _import_batch(db, account_id, [{
        "filename": filename or "import.csv",
        "file_type": "pdf" if _is_pdf(filename, raw_bytes) else "csv",
        "raw_bytes": raw_bytes,
        "rows": parsed_rows,
        "warnings": warnings or [],
        "unparsed_lines": unparsed_lines,
        "total_rows": total_rows if total_rows is not None else len(parsed_rows),
        "error": None,
    }])


def _parse_csv_rows(content, req):
    """Parse CSV bytes with the column mapping into import rows.
    Returns (parsed_rows, total_data_rows). Raises ValueError."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Could not read this file as a CSV (not UTF-8 text).")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ValueError("CSV is empty")
    if req.has_header:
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
            amount = parse_amount(
                row[req.amount_column] if req.amount_column < len(row) else "")
        elif req.debit_column is not None and req.credit_column is not None:
            debit = parse_amount(
                row[req.debit_column] if req.debit_column < len(row) else "")
            credit = parse_amount(
                row[req.credit_column] if req.credit_column < len(row) else "")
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
    return parsed_rows, len(rows)


@router.post("/process")
async def process_import(
    file: Optional[UploadFile] = File(None),
    files: Optional[List[UploadFile]] = File(None),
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
    # JSON list of preview pdf_rows indices whose in/out direction
    # Nick flipped in the preview; sign is reversed on import.
    pdf_flip_rows: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Process an import batch (one or many CSV/PDF files, mixed allowed)
    for one account. Column mapping applies to the CSV files; PDFs are
    pre-parsed. Detects duplicates (DB + within batch), applies rules,
    commits once."""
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

    contents = await _read_uploads(file, files)

    flip_rows = set()
    if pdf_flip_rows:
        import json
        try:
            flip_rows = {int(i) for i in json.loads(pdf_flip_rows)}
        except (ValueError, TypeError):
            raise HTTPException(
                status_code=400,
                detail="pdf_flip_rows must be a JSON list of row indices")

    account = db.query(Account).get(req.account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    has_csv = any(not _is_pdf(name, content) for name, content in contents)
    if has_csv and (req.date_column is None or req.description_column is None):
        raise HTTPException(
            status_code=400,
            detail="Column mapping is required for CSV import",
        )

    # Save bank profile once if the batch contains CSVs.
    if has_csv and req.save_profile:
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

    batches = []
    pdf_row_index = 0  # matches preview pdf_rows order across the batch
    for filename, content in contents:
        if _is_pdf(filename, content):
            try:
                parsed = parse_pdf_statement(content)
            except Exception as exc:
                batches.append({
                    "filename": filename, "file_type": "pdf",
                    "raw_bytes": content, "rows": [],
                    "error": f"Could not parse this PDF: {exc}",
                })
                continue
            if not parsed.transactions:
                batches.append({
                    "filename": filename, "file_type": "pdf",
                    "raw_bytes": content, "rows": [],
                    "warnings": parsed.warnings,
                    "unparsed_lines": len(parsed.unparsed_lines),
                    "error": " ".join(parsed.warnings) or
                             "No transactions could be parsed from this PDF.",
                })
                continue
            rows = []
            for tx in parsed.transactions:
                amount = -tx.amount if pdf_row_index in flip_rows else tx.amount
                rows.append({"date": tx.date,
                             "description": tx.description,
                             "amount": amount, "balance": tx.balance})
                pdf_row_index += 1
            batches.append({
                "filename": filename, "file_type": "pdf",
                "raw_bytes": content,
                "rows": rows,
                "warnings": parsed.warnings,
                "unparsed_lines": len(parsed.unparsed_lines),
                "error": None,
            })
        else:
            try:
                parsed_rows, total = _parse_csv_rows(content, req)
            except Exception as exc:
                batches.append({
                    "filename": filename, "file_type": "csv",
                    "raw_bytes": content, "rows": [], "error": str(exc),
                })
                continue
            batches.append({
                "filename": filename, "file_type": "csv",
                "raw_bytes": content, "rows": parsed_rows,
                "total_rows": total, "error": None,
            })

    if all(batch.get("error") for batch in batches):
        reasons = "; ".join(
            f"{b['filename']}: {b['error']}" for b in batches)
        raise HTTPException(
            status_code=400,
            detail=f"No files could be imported. {reasons}",
        )

    return _import_batch(db, req.account_id, batches)


@router.post("/confirm")
async def confirm_import(
    req: ImportConfirmRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Confirm import — duplicates were already skipped during processing.
    This endpoint exists so the frontend wizard can proceed past the duplicates step."""
    return {"status": "ok", "skipped": len(req.skip_row_indices)}
