"""PDF bank-statement parser (Co-op personal layout first, generic fallback).

Co-op paperless statements: max 25 transactions per statement, columns
Date | Description | Money out | Money in | Balance, an 'S' sub-total
line at the bottom ('OD/S' when overdrawn), partial periods possible.
Text extraction collapses the Money out/in columns, so a transaction
line usually ends with two amounts (amount, running balance) and the
sign is recovered from the balance chain: balance - previous balance
must equal the signed amount. That chain doubles as the safety check —
any break is reported as a warning before anything is imported.

Scanned/image PDFs have no text layer and cannot be parsed; that is
reported, never silently imported as zero rows.
"""
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

# 1,234.56 / -25.00 / £25.00 / 25.00 OD / 25.00CR
AMOUNT_RE = re.compile(
    r"(?P<sign>[-+])?\s*£?\s*(?P<num>\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2})"
    r"\s*(?P<marker>OD|DR|CR)?\b"
)
DATE_PATTERNS = [
    (re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b"), "dmy"),
    (re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2})\b"), "dmy2"),
    (re.compile(r"^(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})\b"), "dMonY"),
    (re.compile(r"^(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{2})\b"), "dMonY2"),
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
    (re.compile(r"^(\d{1,2})\s+([A-Za-z]{3,9})\.?\b(?!\s+\d)"), "dMon"),
]
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"])}

# Lines that are statement furniture, not transactions.
SKIP_RE = re.compile(
    r"^(date\b.*(description|details)|money out|money in|paid out|paid in|"
    r"balance\b.*(£|amount)|page \d+|statement\b|account (number|name|summary)|"
    r"sort code|the co-operative bank|co-operative bank|monzo\b.*statement|"
    r"continued|brought forward.*see|sub.?total)",
    re.IGNORECASE,
)
OPENING_RE = re.compile(
    r"(balance brought forward|opening balance|balance b/f|brought forward)",
    re.IGNORECASE,
)
CLOSING_RE = re.compile(
    r"(balance carried forward|closing balance|balance c/f|carried forward)",
    re.IGNORECASE,
)
# 'S' / 'OD/S' sub-total line, optionally with the subtotal balance.
SUBTOTAL_RE = re.compile(r"^(OD\s*/\s*S|S)\b\s*(.*)$")
IN_KEYWORDS = re.compile(
    r"\b(salary|wages|credit|refund|interest paid|payment received|"
    r"faster payment.*(from|received)|transfer from|deposit)\b", re.IGNORECASE,
)


@dataclass
class ParsedTx:
    date: date
    description: str
    amount: float  # signed: + in, - out
    balance: Optional[float] = None


@dataclass
class ParsedStatement:
    transactions: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    unparsed_lines: list = field(default_factory=list)
    opening_balance: Optional[float] = None
    closing_balance: Optional[float] = None
    pages: int = 0


def extract_text_pages(pdf_bytes: bytes) -> list:
    """Text per page via pypdf. Raises ValueError on unreadable PDF."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise ValueError("PDF is password-protected")
        return [(page.extract_text() or "") for page in reader.pages]
    except ValueError:
        raise
    except Exception as exc:  # PdfReadError etc.
        raise ValueError(f"Could not read PDF: {exc}") from exc


def _parse_leading_date(line: str, default_year: Optional[int]):
    """Return (date, rest_of_line) or (None, line)."""
    for pattern, kind in DATE_PATTERNS:
        m = pattern.match(line)
        if not m:
            continue
        try:
            if kind == "dmy":
                d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            elif kind == "dmy2":
                d = date(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1)))
            elif kind in ("dMonY", "dMonY2"):
                mon = MONTHS.get(m.group(2)[:3].lower())
                if not mon:
                    continue
                year = int(m.group(3))
                if year < 100:
                    year += 2000
                d = date(year, mon, int(m.group(1)))
            elif kind == "ymd":
                d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            else:  # dMon — year from statement period header
                mon = MONTHS.get(m.group(2)[:3].lower())
                if not mon or not default_year:
                    continue
                d = date(default_year, mon, int(m.group(1)))
        except ValueError:
            continue
        return d, line[m.end():].strip()
    return None, line


def _amounts_at_end(text: str):
    """Split trailing amount tokens off a line.

    Returns (description, [(value, sign_hint), ...]) where sign_hint is
    +1/-1 from an explicit sign or DR/CR/OD marker, else None. At most
    three trailing amounts are taken (money out, money in, balance).
    """
    amounts = []
    rest = text
    while len(amounts) < 3:
        # Find the last amount token; it must be at (near) the end.
        matches = list(AMOUNT_RE.finditer(rest))
        if not matches:
            break
        m = matches[-1]
        tail = rest[m.end():].strip()
        if tail not in ("", "OD", "DR", "CR"):
            break
        value = float(m.group("num").replace(",", ""))
        hint = None
        marker = m.group("marker") or (tail or None)
        if m.group("sign") == "-":
            hint = -1
        elif m.group("sign") == "+":
            hint = 1
        if marker in ("OD", "DR"):
            hint = -1
        elif marker == "CR":
            hint = 1
        amounts.append((value, hint))
        rest = rest[:m.start()].strip()
        # A description must remain (or this is a bare balance line).
        if not rest:
            break
    amounts.reverse()
    return rest, amounts


def _statement_year(pages_text: str) -> Optional[int]:
    """Year from a period header like '1 January 2026 to 31 January 2026'."""
    m = re.search(r"\b(20\d{2})\b", pages_text)
    return int(m.group(1)) if m else None


def parse_statement_text(pages: list) -> ParsedStatement:
    """Parse extracted page texts into transactions + warnings."""
    result = ParsedStatement(pages=len(pages))
    full = "\n".join(pages)
    if not full.strip():
        result.warnings.append(
            "No text found in this PDF — it looks like a scanned/image "
            "statement, which can't be imported. Download the original "
            "paperless PDF from online banking instead."
        )
        return result
    default_year = _statement_year(full)

    # Raw rows first: sign of 2-amount rows needs the balance chain.
    raw = []  # dicts: date, description, amounts[(value, hint)]
    in_table = False
    pending = None  # (date, description, original line) awaiting amounts
    for page in pages:
        for raw_line in page.splitlines():
            line = re.sub(r"\s+", " ", raw_line).strip()
            if not line:
                continue

            if OPENING_RE.search(line) and not _parse_leading_date(line, default_year)[0]:
                _, amounts = _amounts_at_end(line)
                if amounts:
                    value, hint = amounts[-1]
                    result.opening_balance = value * (hint or 1)
                    in_table = True
                continue
            if CLOSING_RE.search(line) and not _parse_leading_date(line, default_year)[0]:
                _, amounts = _amounts_at_end(line)
                if amounts:
                    value, hint = amounts[-1]
                    result.closing_balance = value * (hint or 1)
                continue
            subtotal = SUBTOTAL_RE.match(line)
            if subtotal and (in_table or raw):
                if pending is not None:
                    result.unparsed_lines.append(pending[2])
                    pending = None
                # 'S' / 'OD/S' sub-total: furniture. Its balance, when
                # present, is the closing balance of this statement chunk.
                _, amounts = _amounts_at_end(subtotal.group(2))
                if amounts:
                    value, _ = amounts[-1]
                    result.closing_balance = -value if "OD" in subtotal.group(1) else value
                continue
            if SKIP_RE.match(line):
                if re.search(r"\bdate\b", line, re.IGNORECASE):
                    in_table = True
                continue

            tx_date, rest = _parse_leading_date(line, default_year)
            if tx_date:
                if pending is not None:
                    result.unparsed_lines.append(pending[2])
                    pending = None
                description, amounts = _amounts_at_end(rest)
                if amounts and description:
                    raw.append({
                        "date": tx_date,
                        "description": description.strip(" -–—"),
                        "amounts": amounts,
                    })
                    in_table = True
                elif description:
                    # Description wraps: amounts are on the next line.
                    pending = (tx_date, description, line)
                    in_table = True
                elif in_table:
                    result.unparsed_lines.append(line)
                continue

            # No leading date: wrapped description continuation, or noise.
            if pending is not None:
                description, amounts = _amounts_at_end(line)
                if amounts:
                    raw.append({
                        "date": pending[0],
                        "description": (pending[1] + " " + description).strip(),
                        "amounts": amounts,
                    })
                    pending = None
                    continue
                pending = (pending[0], pending[1] + " " + line, pending[2])
                continue
            if raw and in_table:
                _, amounts = _amounts_at_end(line)
                if amounts:
                    # Amounts but no date — a transaction we can't place.
                    result.unparsed_lines.append(line)
                elif len(line) > 2 and not re.search(r"\d{2}/\d{2}/\d{4}", line):
                    raw[-1]["description"] = (
                        raw[-1]["description"] + " " + line
                    ).strip()
            # Lines before the table (address, headers) are ignored.

    if pending is not None:
        result.unparsed_lines.append(pending[2])
    _resolve_amounts(raw, result)
    _check_balance_chain(result)
    return result


def _resolve_amounts(raw: list, result: ParsedStatement):
    prev_balance = result.opening_balance
    for row in raw:
        amounts = row["amounts"]
        amount = None
        balance = None
        if len(amounts) >= 3:
            (out_v, _), (in_v, _), (bal_v, bal_hint) = amounts[-3:]
            balance = bal_v * (bal_hint or 1)
            amount = (in_v or 0) - (out_v or 0)
            if amount == 0:
                amount = None
        elif len(amounts) == 2:
            (value, hint), (bal_v, bal_hint) = amounts
            balance = bal_v * (bal_hint or 1)
            if hint is not None:
                amount = value * hint
            elif prev_balance is not None and abs(abs(balance - prev_balance) - value) < 0.005:
                amount = balance - prev_balance
            elif prev_balance is not None:
                # Chain doesn't fit either sign; keep magnitude, guess
                # sign from keywords, chain check will warn.
                amount = value if IN_KEYWORDS.search(row["description"]) else -value
            else:
                amount = value if IN_KEYWORDS.search(row["description"]) else -value
                result.warnings.append(
                    f"Direction guessed for first transaction "
                    f"'{row['description']}' on {row['date']} (no opening "
                    f"balance in statement) — check it in the preview."
                )
        else:  # single amount, no balance column
            value, hint = amounts[0]
            if hint is not None:
                amount = value * hint
            else:
                amount = value if IN_KEYWORDS.search(row["description"]) else -value
        if amount is None or amount == 0:
            result.unparsed_lines.append(
                f"{row['date']} {row['description']}"
            )
            continue
        result.transactions.append(ParsedTx(
            date=row["date"], description=row["description"],
            amount=round(amount, 2),
            balance=round(balance, 2) if balance is not None else None,
        ))
        if balance is not None:
            prev_balance = balance


def _check_balance_chain(result: ParsedStatement):
    """Opening + ins - outs must chain through every running balance."""
    prev = result.opening_balance
    breaks = 0
    for tx in result.transactions:
        if tx.balance is None:
            continue
        if prev is not None and abs(prev + tx.amount - tx.balance) > 0.005:
            breaks += 1
            if breaks <= 3:
                result.warnings.append(
                    f"Balance doesn't chain at {tx.date} "
                    f"'{tx.description}': expected £{prev + tx.amount:,.2f}, "
                    f"statement shows £{tx.balance:,.2f}. A transaction "
                    f"may have been misread or missed."
                )
        prev = tx.balance
    if breaks > 3:
        result.warnings.append(
            f"…and {breaks - 3} more balance-chain breaks."
        )
    if (result.closing_balance is not None and prev is not None
            and abs(prev - result.closing_balance) > 0.005):
        result.warnings.append(
            f"Closing balance mismatch: transactions end at "
            f"£{prev:,.2f}, statement closing/sub-total shows "
            f"£{result.closing_balance:,.2f}."
        )
    if result.unparsed_lines:
        result.warnings.append(
            f"{len(result.unparsed_lines)} line(s) looked like "
            f"transactions but couldn't be parsed and were NOT imported."
        )


def parse_pdf_statement(pdf_bytes: bytes) -> ParsedStatement:
    return parse_statement_text(extract_text_pages(pdf_bytes))
