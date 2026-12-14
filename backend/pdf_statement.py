"""PDF bank-statement parser (Co-op personal layout first, generic fallback).

Co-op paperless statements: max 25 transactions per statement, columns
Summary | Date | Description | Money out | Money in | Balance, a dated
'BROUGHT FORWARD' opening-balance row under the headers ('OD' suffix =
overdrawn/negative), an 'S' sub-total line at the bottom ('OD/S' when
overdrawn), partial periods possible.

Direction ground truth is column position: when the Money out / Money
in / Balance headers are found as positioned text fragments, each
amount is assigned to a column by its x-position. The running-balance
chain (seeded from BROUGHT FORWARD) is then validation only — where
column and chain disagree, the preview warns and flags the row rather
than silently picking one. When no positioned headers are available,
plain-text parsing falls back to recovering the sign from the balance
chain; rows whose direction had to be guessed are flagged
``direction_uncertain`` so the preview can ask Nick to check/flip them.

Scanned/image PDFs have no text layer and cannot be parsed; that is
reported, never silently imported as zero rows.
"""
import io
import re
from collections import Counter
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
    r"^(date\b.*(description|details)|money\s*out|money\s*in|paid\s*out|"
    r"paid\s*in|balance\b.*(£|amount)|page\s*(number|\d+)|statement\b|"
    r"account\s*(number|name|summary)|sort\s*code|abbreviations\b|"
    r"the co-operative bank|co-operative bank|monzo\b.*statement|"
    r"continued|brought forward.*see|sub.?total)",
    re.IGNORECASE,
)
# Sidebar/footer boilerplate that real Co-op extraction merges into
# transaction lines (headers extract as 'Moneyout'/'Moneyin' with no
# space; the Summary sidebar and small print run straight into the
# table). A transaction description must never contain any of this:
# lines are truncated at the first marker.
BOILERPLATE_RE = re.compile(
    r"(abbreviations\s*:|statement closing balance|sort\s*code|"
    r"page\s*number|money\s*out\s*money\s*in|moneyout|moneyin|"
    r"international\s*bank\s*account|bank\s*identification|"
    r"\biban\b|o/d\s*limit|details of (overdraft|calculations)|"
    r"important\s*information|financial services compensation|"
    r"telephone banking|deposits\s*into\s*this\s*account|"
    r"sub total \(intermediate|overdrawn (intermediate )?balance|"
    r"currency conversion charge|accountname|pagenumber|nilsort)",
    re.IGNORECASE,
)
# Markers that mean the transaction table has ended (footer small
# print follows). 'Statement closing balance' also carries the
# closing balance, extracted before the line is dropped.
FOOTER_RE = re.compile(
    r"(abbreviations\s*:|statement closing balance|"
    r"details of (overdraft|calculations)|important\s*information|"
    r"telephone banking|financial services compensation)",
    re.IGNORECASE,
)
CLOSING_BALANCE_TEXT_RE = re.compile(
    r"statement closing balance\s*£?\s*"
    r"([\d,]+\.\d{2})\s*(OD\s*/\s*S|OD|S|DR|CR)?",
    re.IGNORECASE,
)


def _short(text: str, limit: int = 70) -> str:
    """Truncate for warnings — never dump a giant merged line."""
    text = re.sub(r"\s+", " ", str(text)).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _clean_description(description: str) -> str:
    """Cut boilerplate out of a description and cap its length."""
    description = BOILERPLATE_RE.split(description, maxsplit=1)[0]
    description = re.sub(r"\s+", " ", description).strip(" -–—:;")
    return description[:120].rstrip()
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
    # True when direction was guessed (no column, no usable balance
    # chain) or column assignment and balance chain disagree. The
    # preview flags these and offers a per-row in/out flip.
    direction_uncertain: bool = False


@dataclass
class ParsedStatement:
    transactions: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    unparsed_lines: list = field(default_factory=list)
    opening_balance: Optional[float] = None
    closing_balance: Optional[float] = None
    pages: int = 0


def _open_reader(pdf_bytes: bytes):
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise ValueError("PDF is password-protected")
        return reader
    except ValueError:
        raise
    except Exception as exc:  # PdfReadError etc.
        raise ValueError(f"Could not read PDF: {exc}") from exc


def _pdfminer_pages(pdf_bytes: bytes) -> list:
    """LTPage layouts via pdfminer.six.

    Fallback extractor: real Co-op statements use the abbreviated
    /A85 stream filter (in the ToUnicode CMap), which pypdf 7
    rejects with DeprecationError. pdfminer.six accepts the
    abbreviated filter names (/A85, /AHx, /Fl, /LZW, ...).
    """
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LAParams
    from pdfminer.pdfdocument import PDFPasswordIncorrect
    # Tight margins: default LAParams merges the Summary sidebar and
    # footer small print into the transaction table on real Co-op
    # statements. We mostly consume LTChars, but keep containers
    # from swallowing neighbouring columns too.
    laparams = LAParams(line_margin=0.3, word_margin=0.1,
                        char_margin=1.0, boxes_flow=None)
    try:
        return list(extract_pages(io.BytesIO(pdf_bytes),
                                  laparams=laparams))
    except PDFPasswordIncorrect as exc:
        raise ValueError("PDF is password-protected") from exc
    except Exception as exc:
        raise ValueError(f"Could not read PDF: {exc}") from exc


def _pdfminer_text_pages(pdf_bytes: bytes) -> list:
    """Text per page rebuilt from positioned fragments.

    LTTextContainer text merges sidebar, table and footer into giant
    lines on real Co-op statements; fragment lines (y-grouped,
    x-sorted) keep each visual row separate.
    """
    pages = []
    for fragments in _pdfminer_positioned_pages(pdf_bytes):
        lines = [" ".join(f["text"] for f in line)
                 for line in _group_lines(fragments)]
        pages.append("\n".join(lines))
    return pages


def extract_text_pages(pdf_bytes: bytes) -> list:
    """Text per page. pypdf first, pdfminer.six fallback (e.g. /A85
    streams pypdf 7 refuses). Raises ValueError on unreadable PDF."""
    try:
        reader = _open_reader(pdf_bytes)
        return [(page.extract_text() or "") for page in reader.pages]
    except Exception:
        # Includes pypdf 7 DeprecationError on /A85 streams. If the
        # PDF is genuinely unreadable/password-protected, pdfminer
        # raises the readable ValueError instead.
        return _pdfminer_text_pages(pdf_bytes)


# Rough Helvetica advance widths (fractions of font size) — enough to
# estimate a fragment's right edge for column assignment. Amounts are
# digits/punctuation, where this is close to exact.
_CHAR_WIDTHS = {" ": 0.278, ".": 0.278, ",": 0.278, "-": 0.333,
                "£": 0.556, "/": 0.278, "(": 0.333, ")": 0.333}


def _text_width(text: str, size: float) -> float:
    width = 0.0
    for ch in text:
        if ch.isdigit():
            width += 0.556
        elif ch in _CHAR_WIDTHS:
            width += _CHAR_WIDTHS[ch]
        elif ch.isupper():
            width += 0.667
        else:
            width += 0.5
    return width * (size or 10.0)


def _pypdf_positioned_pages(pdf_bytes: bytes) -> list:
    reader = _open_reader(pdf_bytes)
    pages = []
    for page in reader.pages:
        fragments = []

        def visitor(text, cm, tm, _font, size):
            if not text or not text.strip():
                return
            # Combine text matrix with current transformation matrix.
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            scale = abs(cm[0]) or 1.0
            font_size = (size or 10.0) * scale
            stripped = text.strip()
            # Leading spaces in the fragment shift the visible start.
            lead = len(text) - len(text.lstrip())
            x += _text_width(text[:lead], font_size)
            fragments.append({
                "text": stripped, "x": x, "y": y, "size": font_size,
                "right": x + _text_width(stripped, font_size),
            })

        # No swallow: a failure here (e.g. /A85) must trigger the
        # pdfminer fallback in extract_positioned_pages, not silently
        # degrade to text-only parsing.
        page.extract_text(visitor_text=visitor)
        pages.append(fragments)
    return pages


def _pdfminer_positioned_pages(pdf_bytes: bytes) -> list:
    """Positioned fragments from pdfminer LTChars.

    Chars are grouped into lines by y, then split into fragments at
    wide x gaps (column breaks); ordinary word spaces stay inside a
    fragment so 'Money out', '28 April' and '136.01 OD' survive as
    single fragments, matching the pypdf visitor output shape.
    """
    from pdfminer.layout import LTChar

    def collect(element, chars):
        if isinstance(element, LTChar):
            chars.append(element)
        elif hasattr(element, "__iter__"):
            for child in element:
                collect(child, chars)

    pages = []
    for page in _pdfminer_pages(pdf_bytes):
        chars = []
        collect(page, chars)
        # Group into visual lines (top first).
        lines = []
        for ch in sorted(chars, key=lambda c: -c.y0):
            tol = max(1.5, (ch.size or 10.0) * 0.3)
            if lines and abs(lines[-1][0].y0 - ch.y0) <= tol:
                lines[-1].append(ch)
            else:
                lines.append([ch])
        fragments = []
        for line in lines:
            line.sort(key=lambda c: c.x0)
            current = [line[0]]
            for ch in line[1:]:
                prev = current[-1]
                gap = ch.x0 - prev.x1
                # Column break: much wider than a word space.
                if gap > max(5.0, (ch.size or 10.0) * 0.6):
                    fragments.append(current)
                    current = [ch]
                else:
                    current.append(ch)
            fragments.append(current)
        page_fragments = []
        for group in fragments:
            text = "".join(c.get_text() for c in group).strip()
            if not text:
                continue
            page_fragments.append({
                "text": re.sub(r"\s+", " ", text),
                "x": group[0].x0,
                "y": group[0].y0,
                "size": group[0].size or 10.0,
                "right": group[-1].x1,
            })
        pages.append(page_fragments)
    return pages


def extract_positioned_pages(pdf_bytes: bytes) -> list:
    """Positioned text fragments per page: [{text, x, y, size, right}].

    Coordinates are PDF user space (origin bottom-left). pypdf first,
    pdfminer.six fallback (e.g. /A85 streams). Raises ValueError on
    unreadable PDF, like extract_text_pages.
    """
    try:
        return _pypdf_positioned_pages(pdf_bytes)
    except Exception:
        return _pdfminer_positioned_pages(pdf_bytes)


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
                year = (default_year(mon, int(m.group(1)))
                        if callable(default_year) else default_year)
                if not year:
                    continue
                d = date(year, mon, int(m.group(1)))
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
        if tail not in ("", "OD", "DR", "CR", "S", "OD/S"):
            break
        value = float(m.group("num").replace(",", ""))
        hint = None
        marker = m.group("marker") or (tail or None)
        if m.group("sign") == "-":
            hint = -1
        elif m.group("sign") == "+":
            hint = 1
        if marker in ("OD", "DR") or tail == "OD/S":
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


_MONTH_NAME = (r"(January|February|March|April|May|June|July|August|"
               r"September|October|November|December|Jan|Feb|Mar|Apr|"
               r"Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)")


def _mk_date(day, month_name, year):
    mon = MONTHS.get(month_name[:3].lower())
    if not mon:
        return None
    try:
        return date(int(year), mon, int(day))
    except ValueError:
        return None


def _statement_period(pages_text: str):
    """(start, end) dates from a statement period header, or None.

    Handles '28 April 2026 to 27 May 2026', '28 April to 27 May 2026'
    and '28/04/2026 to 27/05/2026'. Deliberately NOT 'first 20xx in
    the text': real Co-op statements carry boilerplate mentioning
    2007 (authorisation/copyright lines) before the period header,
    which used to date every transaction 2007.
    """
    text = re.sub(r"\s+", " ", pages_text)
    m = re.search(
        rf"\b(\d{{1,2}})\s+{_MONTH_NAME}\s+(20\d{{2}})\s*"
        rf"(?:to|-|–|—|until)\s*(\d{{1,2}})\s+{_MONTH_NAME}\s+(20\d{{2}})\b",
        text, re.IGNORECASE)
    if m:
        start = _mk_date(m.group(1), m.group(2), m.group(3))
        end = _mk_date(m.group(4), m.group(5), m.group(6))
        if start and end:
            return start, end
    m = re.search(
        rf"\b(\d{{1,2}})\s+{_MONTH_NAME}\s*"
        rf"(?:to|-|–|—|until)\s*(\d{{1,2}})\s+{_MONTH_NAME}\s+(20\d{{2}})\b",
        text, re.IGNORECASE)
    if m:
        end = _mk_date(m.group(3), m.group(4), m.group(5))
        if end:
            start = _mk_date(m.group(1), m.group(2), end.year)
            if start and start > end:  # Dec -> Jan crossover
                start = _mk_date(m.group(1), m.group(2), end.year - 1)
            if start:
                return start, end
    m = re.search(
        r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\s*"
        r"(?:to|-|–|—|until)\s*(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b",
        text)
    if m:
        try:
            return (date(int(m.group(3)), int(m.group(2)), int(m.group(1))),
                    date(int(m.group(6)), int(m.group(5)), int(m.group(4))))
        except ValueError:
            pass
    return None


def _statement_year(pages_text: str):
    """Year resolver for year-less row dates ('28 April').

    Returns a callable(month, day) -> year, or None. Preference:
    statement period header (handles Dec-Jan crossover, where
    December rows belong to the earlier year); else the most
    frequent plausible year in the document (boilerplate years like
    2007 lose to the year the statement actually repeats, and
    implausible years are ignored).
    """
    period = _statement_period(pages_text)
    if period:
        start, end = period

        def resolve(month, day, _start=start, _end=end):
            candidates = []
            for year in range(_start.year, _end.year + 1):
                try:
                    candidates.append(date(year, month, day))
                except ValueError:
                    pass
            for cand in candidates:
                if _start <= cand <= _end:
                    return cand.year
            if candidates:  # just outside period: nearest edge wins
                return min(candidates,
                           key=lambda c: min(abs((c - _start).days),
                                             abs((c - _end).days))).year
            return _end.year

        return resolve

    this_year = date.today().year
    years = [int(y) for y in re.findall(r"\b(20\d{2})\b", pages_text)
             if 2010 <= int(y) <= this_year + 1]
    if not years:
        return None
    best = Counter(years).most_common(1)[0][0]
    return lambda month, day: best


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
    table_ended = False
    pending = None  # (date, description, original line) awaiting amounts
    for page in pages:
        for raw_line in page.splitlines():
            line = re.sub(r"\s+", " ", raw_line).strip()
            if not line:
                continue

            # Sidebar/footer boilerplate merged into the line:
            # capture a closing balance, truncate at the marker, and
            # treat footer markers as the end of the table so small
            # print never appends to the last transaction.
            closing = CLOSING_BALANCE_TEXT_RE.search(line)
            if closing:
                value = float(closing.group(1).replace(",", ""))
                marker = (closing.group(2) or "").upper()
                result.closing_balance = -value if "OD" in marker \
                    or marker == "DR" else value
            boiler = BOILERPLATE_RE.search(line)
            if boiler:
                footer = bool(FOOTER_RE.search(line[boiler.start():]))
                line = line[:boiler.start()].strip()
                if not line:
                    if footer:
                        if pending is not None:
                            result.unparsed_lines.append(
                                _short(pending[2]))
                            pending = None
                        in_table = False
                        table_ended = True
                    continue
                # Transaction text before the marker still parses;
                # footer small print after it is ignored via
                # table_ended once this line is processed.
                if footer:
                    table_ended = True

            # Opening/closing rows are furniture, not transactions —
            # including the dated Co-op form '28 April BROUGHT FORWARD
            # 136.01 OD' (OD = overdrawn, so the seed balance is
            # negative). They seed/close the balance chain.
            if OPENING_RE.search(line):
                _, amounts = _amounts_at_end(line)
                if amounts:
                    value, hint = amounts[-1]
                    result.opening_balance = value * (hint or 1)
                    in_table = True
                    table_ended = False
                    continue
            if CLOSING_RE.search(line):
                _, amounts = _amounts_at_end(line)
                if amounts:
                    value, hint = amounts[-1]
                    result.closing_balance = value * (hint or 1)
                    continue
            subtotal = SUBTOTAL_RE.match(line)
            if subtotal and (in_table or raw):
                if pending is not None:
                    result.unparsed_lines.append(_short(pending[2]))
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
                    table_ended = False
                continue

            tx_date, rest = _parse_leading_date(line, default_year)
            if not tx_date and (in_table or table_ended):
                # Summary-column text can be interleaved before the
                # date ('Account name 28 April ...'). Accept a date
                # starting shortly into the line, ignoring the prefix.
                for pos in range(1, min(len(line), 40)):
                    if line[pos - 1] == " ":
                        tx_date, rest = _parse_leading_date(
                            line[pos:], default_year)
                        if tx_date:
                            break
            if tx_date and table_ended and not boiler:
                continue  # footer small print with a date-like line
            if tx_date:
                if pending is not None:
                    result.unparsed_lines.append(_short(pending[2]))
                    pending = None
                description, amounts = _amounts_at_end(rest)
                description = _clean_description(description)
                if amounts and description:
                    raw.append({
                        "date": tx_date,
                        "description": description,
                        "amounts": amounts,
                    })
                    in_table = True
                elif description:
                    # Description wraps: amounts are on the next line.
                    pending = (tx_date, description, _short(line))
                    in_table = True
                elif in_table:
                    result.unparsed_lines.append(_short(line))
                continue
            if table_ended:
                continue  # footer small print, not a continuation

            # No leading date: wrapped description continuation, or noise.
            if pending is not None:
                description, amounts = _amounts_at_end(line)
                if amounts:
                    raw.append({
                        "date": pending[0],
                        "description": _clean_description(
                            pending[1] + " " + description),
                        "amounts": amounts,
                    })
                    pending = None
                    continue
                pending = (pending[0],
                           _clean_description(pending[1] + " " + line),
                           pending[2])
                continue
            if raw and in_table:
                _, amounts = _amounts_at_end(line)
                if amounts:
                    # Amounts but no date — a transaction we can't place.
                    result.unparsed_lines.append(_short(line))
                elif len(line) > 2 and not re.search(r"\d{2}/\d{2}/\d{4}", line):
                    raw[-1]["description"] = _clean_description(
                        raw[-1]["description"] + " " + line)
            # Lines before the table (address, headers) are ignored.

    if pending is not None:
        result.unparsed_lines.append(_short(pending[2]))
    _resolve_amounts(raw, result)
    _check_balance_chain(result)
    return result


def _resolve_amounts(raw: list, result: ParsedStatement):
    prev_balance = result.opening_balance
    for row in raw:
        amounts = row["amounts"]
        amount = None
        balance = None
        uncertain = False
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
                uncertain = True
            else:
                amount = value if IN_KEYWORDS.search(row["description"]) else -value
                uncertain = True
                result.warnings.append(
                    f"Direction guessed for transaction "
                    f"'{_short(row['description'], 50)}' on {row['date']} (no opening "
                    f"balance in statement) — check it in the preview."
                )
        else:  # single amount, no balance column
            value, hint = amounts[0]
            if hint is not None:
                amount = value * hint
            else:
                amount = value if IN_KEYWORDS.search(row["description"]) else -value
                uncertain = True
        if amount is None or amount == 0:
            result.unparsed_lines.append(_short(
                f"{row['date']} {row['description']}"))
            continue
        result.transactions.append(ParsedTx(
            date=row["date"], description=row["description"],
            amount=round(amount, 2),
            balance=round(balance, 2) if balance is not None else None,
            direction_uncertain=uncertain,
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
                    f"'{_short(tx.description, 50)}': expected £{prev + tx.amount:,.2f}, "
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


# ── Positioned (column) parsing ──────────────────────────────────────
# When Money out / Money in / Balance headers exist as separate
# positioned fragments, column position is the ground truth for
# direction — a credit sitting under 'Money in' is money in, whatever
# the balance chain says. The chain then only validates.

_AMOUNT_FULL_RE = re.compile(
    r"^[-+]?\s*£?\s*\d{1,3}(?:,\d{3})*\.\d{2}\s*(OD|DR|CR)?$"
    r"|^[-+]?\s*£?\s*\d+\.\d{2}\s*(OD|DR|CR)?$"
)


def _group_lines(fragments: list) -> list:
    """Group fragments into visual lines (top first), each x-sorted."""
    lines = []
    for frag in sorted(fragments, key=lambda f: -f["y"]):
        tol = max(1.5, frag["size"] * 0.3)
        if lines and abs(lines[-1][0]["y"] - frag["y"]) <= tol:
            lines[-1].append(frag)
        else:
            lines.append([frag])
    return [sorted(line, key=lambda f: f["x"]) for line in lines]


_HEADER_TOKEN_RE = re.compile(
    r"(money\s*out|paid\s*out|money\s*in|paid\s*in|balance|"
    r"description|details|transaction|withdrawals|deposits|"
    r"debit|credit|date)",
    re.IGNORECASE,
)
_HEADER_KEYS = {
    "moneyout": "out", "paidout": "out", "withdrawals": "out",
    "debit": "out", "moneyin": "in", "paidin": "in",
    "deposits": "in", "credit": "in", "balance": "balance",
    "date": "date", "description": "description",
    "details": "description", "transaction": "description",
}


def _find_columns(line: list):
    """Column geometry from a header line, or None.

    Real Co-op extraction gives 'Moneyout'/'Moneyin' with no space,
    split 'Money' + 'out' fragments, or the whole header merged into
    one fragment. Header tokens are therefore scanned inside every
    fragment, with token x estimated from character offsets.
    """
    merged = []
    i = 0
    while i < len(line):
        frag = line[i]
        text = frag["text"].lower()
        if text in ("money", "paid") and i + 1 < len(line) \
                and line[i + 1]["text"].lower() in ("out", "in"):
            nxt = line[i + 1]
            merged.append({
                "text": f"{frag['text']} {nxt['text']}",
                "x": frag["x"], "y": frag["y"], "size": frag["size"],
                "right": nxt["right"],
            })
            i += 2
        else:
            merged.append(frag)
            i += 1

    joined = " ".join(f["text"] for f in merged)
    if FOOTER_RE.search(joined) or "closing" in joined.lower():
        return None  # footer line mentioning balance, not the header
    found = {}
    for frag in merged:
        for m in _HEADER_TOKEN_RE.finditer(frag["text"]):
            key = _HEADER_KEYS[re.sub(r"\s+", "", m.group(1).lower())]
            if key in found:
                continue
            x = frag["x"] + _text_width(frag["text"][:m.start()],
                                         frag["size"])
            # A token filling its whole fragment keeps the measured
            # right edge; inside a merged fragment, estimate it.
            if m.start() == 0 and m.end() == len(frag["text"].strip()):
                right = frag["right"]
            else:
                right = x + _text_width(m.group(1), frag["size"])
            found[key] = {"x": x, "right": right, "size": frag["size"],
                          "y": frag["y"]}
    if not all(k in found for k in ("out", "in", "balance")):
        return None
    if not (found["out"]["x"] < found["in"]["x"] < found["balance"]["x"]):
        return None
    cols = {
        # Amounts are right-aligned under their header, so assign by
        # right edge against boundaries midway between header right
        # edges.
        "out_in_boundary": (found["out"]["right"] + found["in"]["right"]) / 2,
        "in_balance_boundary":
            (found["in"]["right"] + found["balance"]["right"]) / 2,
        "amounts_from_x": found["out"]["x"] - 15,
        "date_x": found["date"]["x"] if "date" in found else None,
        "description_x": (found["description"]["x"]
                          if "description" in found else None),
        "header_size": max(found[k]["size"]
                           for k in ("out", "in", "balance")),
    }
    return cols


def _column_of(frag, cols) -> Optional[str]:
    if frag["right"] < cols["out_in_boundary"]:
        return "out"
    if frag["right"] < cols["in_balance_boundary"]:
        return "in"
    return "balance"


def parse_positioned(pages_fragments: list, full_text: str):
    """Parse using column positions. Returns ParsedStatement, or None
    when no positioned Money out/in/Balance header is found."""
    result = ParsedStatement(pages=len(pages_fragments))
    default_year = _statement_year(full_text)
    cols = None
    raw = []  # {date, description, out, in, balance, unassigned}
    pending = None
    table_ended = False

    def flush_pending_unparsed():
        nonlocal pending
        if pending is not None:
            result.unparsed_lines.append(_short(
                f"{pending['date']} {pending['description']}"))
            pending = None

    for fragments in pages_fragments:
        for line in _group_lines(fragments):
            header_cols = _find_columns(line)
            if header_cols:
                cols = header_cols
                table_ended = False
                continue
            if cols is None or table_ended:
                continue  # preamble, or footer small print after table

            date_x = cols["date_x"]
            desc_x = cols["description_x"]

            # Closing balance may hide in sidebar/footer text merged
            # into this line; capture it before truncating boilerplate.
            joined = " ".join(f["text"] for f in line)
            closing = CLOSING_BALANCE_TEXT_RE.search(joined)
            if closing:
                value = float(closing.group(1).replace(",", ""))
                marker = (closing.group(2) or "").upper()
                result.closing_balance = -value if "OD" in marker \
                    or marker == "DR" else value

            # Truncate boilerplate fragments. A marker in the table
            # area ends the table after this line; a sidebar marker
            # (left of Date) only drops that fragment.
            end_after = False
            cleaned = []
            for frag in line:
                marker = BOILERPLATE_RE.search(frag["text"])
                if marker:
                    prefix = frag["text"][:marker.start()].strip()
                    if prefix:
                        cleaned.append({**frag, "text": prefix})
                    if date_x is None or frag["x"] >= date_x - 5:
                        end_after = True
                        break
                    continue
                cleaned.append(frag)
            line = cleaned

            # Drop Summary-sidebar fragments left of the Date column,
            # and small print (sidebar/footer set in a smaller face
            # than the table header).
            if date_x is not None:
                line = [f for f in line if f["right"] > date_x - 5]
            min_size = cols.get("header_size", 10.0) * 0.72
            line = [f for f in line
                    if f["size"] >= min_size
                    or _AMOUNT_FULL_RE.match(f["text"])]
            if not line:
                if end_after:
                    flush_pending_unparsed()
                    table_ended = True
                continue

            amounts = {}       # column -> (value, hint)
            unassigned = []    # amount fragments left of Money out
            desc_parts = []
            tx_date = None
            marker_hint = None

            def add_description(text, frag, base_x=None):
                """Append description text, extracting trailing amounts
                merged into the same fragment ('TESCO 25.00 1,838.99'
                as one Tj string) and assigning them to columns by
                estimated token position."""
                description, trailing = _amounts_at_end(text)
                if trailing and (len(trailing) >= 2
                                 or frag["right"] > cols["amounts_from_x"]
                                 or trailing[-1][1] is not None
                                 or OPENING_RE.search(text)
                                 or CLOSING_RE.search(text)):
                    tokens = list(AMOUNT_RE.finditer(text))[-len(trailing):]
                    origin = frag["x"] if base_x is None else base_x
                    rights = [origin + _text_width(
                        text[:token.end()], frag["size"])
                        for token in tokens]
                    if len(trailing) >= 3:
                        # out, in, balance in order
                        for col, pair in zip(
                                ("out", "in", "balance"), trailing[-3:]):
                            amounts.setdefault(col, pair)
                    elif len(trailing) == 2 and \
                            rights[-1] < cols["in_balance_boundary"]:
                        # Merged row text flows left of the columns, so
                        # positions mean nothing: amount + balance,
                        # direction from the balance chain.
                        unassigned.append(trailing[0])
                        amounts.setdefault("balance", trailing[1])
                    else:
                        for (value, hint), right in zip(trailing, rights):
                            if right < cols["amounts_from_x"]:
                                unassigned.append((value, hint))
                            else:
                                amounts.setdefault(
                                    _column_of({"right": right}, cols),
                                    (value, hint))
                    text = description
                if text.strip():
                    desc_parts.append(text.strip())
            for frag in line:
                text = frag["text"]
                if text.upper() in ("OD", "DR", "CR") \
                        and frag["x"] >= cols["amounts_from_x"]:
                    marker_hint = -1 if text.upper() in ("OD", "DR") else 1
                    continue
                if _AMOUNT_FULL_RE.match(text) \
                        and frag["x"] >= cols["amounts_from_x"] - 30:
                    value = float(re.sub(r"[£,\s]", "", text)
                                  .rstrip("ODCR").replace("+", ""))
                    hint = None
                    if text.lstrip().startswith("-"):
                        hint = -1
                    m = re.search(r"(OD|DR|CR)\s*$", text)
                    if m:
                        hint = -1 if m.group(1) in ("OD", "DR") else 1
                    if frag["right"] < cols["amounts_from_x"]:
                        unassigned.append((abs(value), hint))
                    else:
                        amounts[_column_of(frag, cols)] = (abs(value), hint)
                    continue
                if tx_date is None and (desc_x is None or frag["x"] < desc_x):
                    parsed_date, rest = _parse_leading_date(text, default_year)
                    if not parsed_date:
                        # Date buried after sidebar junk in a merged
                        # fragment, e.g. ':33 13 February SHOP ...'.
                        for pos in range(1, min(len(text), 40)):
                            if text[pos - 1] == " ":
                                parsed_date, rest = _parse_leading_date(
                                    text[pos:], default_year)
                                if parsed_date:
                                    break
                    if parsed_date:
                        tx_date = parsed_date
                        if rest:
                            add_description(
                                rest, frag,
                                base_x=frag["x"] + _text_width(
                                    text[:len(text) - len(rest)],
                                    frag["size"]))
                        continue
                if desc_x is None or frag["x"] >= desc_x - 5 \
                        or pending is not None or tx_date is not None \
                        or OPENING_RE.search(text) \
                        or CLOSING_RE.search(text):
                    add_description(text, frag)
                # Fragments between Date and Description that aren't a
                # date are sidebar noise; ignore.

            if marker_hint is not None and amounts:
                # Standalone OD/DR/CR applies to the rightmost amount
                # (the balance, in Co-op layout).
                col = max(amounts, key=lambda c: ("out", "in", "balance").index(c))
                value, _ = amounts[col]
                amounts[col] = (value, marker_hint)

            description = _clean_description(" ".join(desc_parts))

            if tx_date is None and not description and pending is None \
                    and set(amounts) == {"balance"} and not unassigned:
                # Lone balance: the 'S' sub-total marker sat left of
                # the Date column (Summary sidebar) and was dropped.
                value, hint = amounts["balance"]
                result.closing_balance = value * (hint or 1)
                continue
            if OPENING_RE.search(description) or CLOSING_RE.search(description):
                flush_pending_unparsed()
                bal = amounts.get("balance") or amounts.get("in") \
                    or amounts.get("out") or (
                        unassigned[-1] if unassigned else None)
                if bal:
                    value, hint = bal
                    signed = value * (hint or 1)
                    if OPENING_RE.search(description):
                        result.opening_balance = signed
                    else:
                        result.closing_balance = signed
                continue
            subtotal = SUBTOTAL_RE.match(description)
            if subtotal and tx_date is None:
                flush_pending_unparsed()
                bal = amounts.get("balance") or amounts.get("in") \
                    or amounts.get("out") or (
                        unassigned[-1] if unassigned else None)
                if bal:
                    value, hint = bal
                    result.closing_balance = value * (
                        hint if hint is not None
                        else (-1 if "OD" in subtotal.group(1) else 1))
                continue
            if SKIP_RE.match(description) and tx_date is None and not amounts:
                continue

            row = {
                "date": tx_date, "description": description,
                "amounts": amounts, "unassigned": unassigned,
            }
            if tx_date and (amounts or unassigned):
                flush_pending_unparsed()
                raw.append(row)
            elif tx_date and description:
                flush_pending_unparsed()
                pending = row  # amounts on the wrapped next line
            elif pending is not None and (amounts or unassigned):
                pending["description"] = _clean_description(
                    pending["description"] + " " + description)
                pending["amounts"] = amounts
                pending["unassigned"] = unassigned
                raw.append(pending)
                pending = None
            elif description and pending is not None:
                pending["description"] = _clean_description(
                    pending["description"] + " " + description)
            elif description and raw and not amounts:
                raw[-1]["description"] = _clean_description(
                    raw[-1]["description"] + " " + description)
            elif amounts or unassigned:
                result.unparsed_lines.append(_short(
                    description or "amounts with no date/description"))
            if end_after:
                flush_pending_unparsed()
                table_ended = True

    flush_pending_unparsed()
    if cols is None:
        return None
    _resolve_positioned(raw, result)
    _check_balance_chain(result)
    return result


def _resolve_positioned(raw: list, result: ParsedStatement):
    prev_balance = result.opening_balance
    for row in raw:
        amounts = row["amounts"]
        balance = None
        if "balance" in amounts:
            value, hint = amounts["balance"]
            balance = value * (hint or 1)
        out_v = amounts.get("out", (None, None))[0]
        in_v = amounts.get("in", (None, None))[0]
        amount = None
        uncertain = False
        if out_v is not None or in_v is not None:
            # Column position is ground truth.
            amount = (in_v or 0) - (out_v or 0)
            if out_v and in_v:
                result.warnings.append(
                    f"Both Money out and Money in filled for "
                    f"'{_short(row['description'], 50)}' on {row['date']} — imported "
                    f"the net amount; check it in the preview.")
                uncertain = True
            if (prev_balance is not None and balance is not None
                    and amount != 0
                    and abs((balance - prev_balance) + amount) < 0.005):
                # Chain says exactly the opposite direction.
                result.warnings.append(
                    f"Column position and balance chain disagree on "
                    f"direction for '{_short(row['description'], 50)}' on "
                    f"{row['date']} — imported as shown in the "
                    f"{'Money in' if amount > 0 else 'Money out'} "
                    f"column; flip it in the preview if that's wrong.")
                uncertain = True
        elif row["unassigned"]:
            value, hint = row["unassigned"][0]
            if hint is not None:
                amount = value * hint
            elif (prev_balance is not None and balance is not None
                    and abs(abs(balance - prev_balance) - value) < 0.005):
                amount = balance - prev_balance
            else:
                amount = value if IN_KEYWORDS.search(
                    row["description"]) else -value
                uncertain = True
                result.warnings.append(
                    f"Direction guessed for '{_short(row['description'], 50)}' on "
                    f"{row['date']} (amount outside the Money out/in "
                    f"columns) — check it in the preview.")
        if amount is None or amount == 0:
            result.unparsed_lines.append(_short(
                f"{row['date']} {row['description']}"))
            continue
        result.transactions.append(ParsedTx(
            date=row["date"], description=row["description"].strip(" -–—"),
            amount=round(amount, 2),
            balance=round(balance, 2) if balance is not None else None,
            direction_uncertain=uncertain,
        ))
        if balance is not None:
            prev_balance = balance


def parse_pdf_statement(pdf_bytes: bytes) -> ParsedStatement:
    pages = extract_text_pages(pdf_bytes)
    full = "\n".join(pages)
    if full.strip():
        try:
            positioned = parse_positioned(
                extract_positioned_pages(pdf_bytes), full)
        except Exception:
            positioned = None
        if positioned is not None and positioned.transactions:
            text_parsed = parse_statement_text(pages)
            # Column direction is better, but not if it missed most
            # rows the text path found.
            if len(positioned.transactions) >= \
                    0.8 * len(text_parsed.transactions):
                return positioned
            return text_parsed
    return parse_statement_text(pages)
