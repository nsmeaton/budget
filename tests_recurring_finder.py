"""Synthetic tests for recurring-finder.py. No real bank data.

Run: python3 -m pytest tests_recurring_finder.py
(or plain python3 tests_recurring_finder.py)
"""
import importlib.util
import sys
from datetime import date
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "recurring_finder", Path(__file__).parent / "recurring-finder.py")
rf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rf)


# ── synthetic PDF builders (positioned fragments, Co-op layout) ─────

def make_positioned_pdf(pages):
    def esc(s):
        return s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    objects, page_nums, content_nums = [], [], []
    next_num = 4
    for rows in pages:
        stream = []
        for row in rows:
            for x, y, text in row:
                stream.append(
                    f"BT /F1 10 Tf 1 0 0 1 {x} {y} Tm ({esc(text)}) Tj ET")
        data = "\n".join(stream).encode("latin-1")
        content_nums.append(next_num)
        objects.append((next_num, b"<< /Length %d >>\nstream\n%s\nendstream"
                        % (len(data), data)))
        next_num += 1
        page_nums.append(next_num)
        objects.append((next_num,
                        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                        b"/Contents %d 0 R /Resources << /Font << /F1 3 0 R >> >> >>"
                        % content_nums[-1]))
        next_num += 1
    kids = " ".join(f"{n} 0 R" for n in page_nums)
    objects += [
        (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
        (2, f"<< /Type /Pages /Kids [{kids}] /Count {len(page_nums)} >>".encode()),
        (3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"),
    ]
    objects.sort()
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for num, body in objects:
        offsets[num] = len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (num, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % next_num
    for num in range(1, next_num):
        out += b"%010d 00000 n \n" % offsets[num]
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF"
            % (next_num, xref))
    return bytes(out)


HEADER = [(20, 800, "Summary"), (150, 800, "Date"),
          (220, 800, "Description"), (400, 800, "Money out"),
          (470, 800, "Money in"), (540, 800, "Balance")]


def coop_statement(year, month, rows, opening=1000.00, boilerplate=False):
    """rows: [(day, description, signed_amount)] -> positioned PDF bytes."""
    import calendar as _cal
    month_name = _cal.month_name[month]
    last_day = _cal.monthrange(year, month)[1]
    page = []
    y = 825
    if boilerplate:
        page.append([(20, y, "Authorised and regulated since 2007. "
                             "Copyright 2007.")])
        y -= 15
    page.append([(20, y, f"Statement 1 {month_name} {year} to "
                         f"{last_day} {month_name} {year}")])
    page.append(HEADER)
    balance = opening
    page.append([(150, 780, f"1 {month_name}"),
                 (220, 780, "BROUGHT FORWARD"),
                 (545, 780, f"{balance:,.2f}")])
    y = 760
    for day, desc, amount in rows:
        balance = round(balance + amount, 2)
        row = [(150, y, f"{day} {month_name}"), (220, y, desc)]
        if amount < 0:
            row.append((415, y, f"{abs(amount):,.2f}"))
        else:
            row.append((475, y, f"{amount:,.2f}"))
        row.append((545, y, f"{balance:,.2f}"))
        page.append(row)
        y -= 20
    page.append([(20, y, "S"), (545, y, f"{balance:,.2f}")])
    return make_positioned_pdf([page]), balance


def year_of_statements():
    """12 synthetic monthly Co-op PDFs, 2026, with recurring items."""
    pdfs, balance = [], 1000.00
    for month in range(1, 13):
        netflix = -10.99 if month <= 6 else -12.99   # price rise in July
        gas = -(60 + month * 3)                       # variable utility
        rows = [
            (1, "DIRECT DEBIT NETFLIX.COM", netflix),
            (5, "DIRECT DEBIT BRITISH GAS ENERGY", gas),
            (15, "TRANSFER TO SAVINGS", -200.00),
            (25, "ACME PAYROLL LIMITED", 2500.00),
            (27, "CARD PAYMENT RANDOM SHOP", -13.37),  # noise-ish monthly
        ]
        if month == 3:
            rows.append((10, "ANNUAL INSURANCE CO", -240.00))
        pdf, balance = coop_statement(2026, month, rows, opening=balance,
                                      boilerplate=True)
        pdfs.append(pdf)
    # Second annual insurance payment, Mar 2027, for annual cadence.
    pdf, balance = coop_statement(
        2027, 3, [(10, "ANNUAL INSURANCE CO", -252.00),
                  (25, "ACME PAYROLL LIMITED", 2500.00)],
        opening=balance, boilerplate=True)
    pdfs.append(pdf)
    return pdfs


# ── tests ────────────────────────────────────────────────────────────

def test_pdf_boilerplate_2007_year_fixed():
    pdf, _ = coop_statement(2026, 4, [(29, "ACME PAYROLL", 2000.00)],
                            boilerplate=True)
    parsed = rf.parse_pdf_statement(pdf)
    assert [t.date for t in parsed.transactions] == [date(2026, 4, 29)]


def test_pdf_recurring_end_to_end():
    txs = []
    for i, pdf in enumerate(year_of_statements()):
        parsed = rf.parse_pdf_statement(pdf)
        txs += [rf.Tx(t.date, t.description, t.amount, f"stmt{i}.pdf")
                for t in parsed.transactions]
    out, money_in, transfers = rf.find_recurring(rf.dedupe(txs))
    by_name = {r.name: r for r in out}
    assert by_name["Netflix"].cadence == "monthly"
    assert by_name["Netflix"].price_change == (10.99, 12.99)
    assert by_name["British Gas"].fixed is False
    assert by_name["Annual Insurance"].cadence == "annual"
    assert by_name["Annual Insurance"].provisional is True
    salary = {r.name: r for r in money_in}
    assert salary["Acme Payroll"].cadence == "monthly"
    assert salary["Acme Payroll"].typical_amount == 2500.00
    assert transfers and transfers[0].typical_amount == 200.00
    assert all("Savings" not in r.name for r in out)


def test_overlap_dedupe():
    pdf, _ = coop_statement(2026, 4, [(29, "TESCO STORES", -25.00),
                                      (29, "TESCO STORES", -25.00)])
    txs = []
    for source in ("a.pdf", "b.pdf"):  # same statement twice
        parsed = rf.parse_pdf_statement(pdf)
        txs += [rf.Tx(t.date, t.description, t.amount, source)
                for t in parsed.transactions]
    assert len(rf.dedupe(txs)) == 2  # genuine pair kept, overlap dropped


COOP_CSV = """List of transactions
Date,Description,Type,Money In,Money Out,Balance
01/01/2026,DIRECT DEBIT NETFLIX.COM,DD,,10.99,989.01
01/02/2026,DIRECT DEBIT NETFLIX.COM,DD,,10.99,978.02
01/03/2026,DIRECT DEBIT NETFLIX.COM,DD,,10.99,967.03
01/04/2026,DIRECT DEBIT NETFLIX.COM,DD,,10.99,956.04
25/01/2026,ACME PAYROLL LIMITED,FPI,"2,500.00",,3456.04
25/02/2026,ACME PAYROLL LIMITED,FPI,"2,500.00",,5956.04
25/03/2026,ACME PAYROLL LIMITED,FPI,"2,500.00",,8456.04
14/02/2026,ONE OFF GIFT SHOP,POS,,42.00,8414.04
Date and Time: 01/05/2026 7:55 PM,,,,,Page 1 of 1
"""

MONZO_CSV = """Transaction ID,Date,Time,Type,Name,Emoji,Category,Amount,Currency,Local amount,Local currency,Notes and #tags,Address,Receipt,Description,Category split,Money Out,Money In
tx_1,02/01/2026,09:00:00,Direct Debit,Spotify,,Entertainment,-11.99,GBP,-11.99,GBP,,,,Spotify Premium,,11.99,
tx_2,02/02/2026,09:00:00,Direct Debit,Spotify,,Entertainment,-11.99,GBP,-11.99,GBP,,,,Spotify Premium,,11.99,
tx_3,02/03/2026,09:00:00,Direct Debit,Spotify,,Entertainment,-11.99,GBP,-11.99,GBP,,,,Spotify Premium,,11.99,
tx_4,02/04/2026,09:00:00,Direct Debit,Spotify,,Entertainment,-11.99,GBP,-11.99,GBP,,,,Spotify Premium,,11.99,
"""


def test_coop_csv_title_footer_and_detection():
    txs = rf.parse_csv_text(COOP_CSV, "coop.csv")
    assert len(txs) == 8
    out, money_in, _ = rf.find_recurring(txs)
    assert [r.name for r in out] == ["Netflix"]
    assert out[0].annualised == 131.88
    assert money_in[0].typical_amount == 2500.00


def test_monzo_csv():
    txs = rf.parse_csv_text(MONZO_CSV, "monzo.csv")
    assert len(txs) == 4
    out, _, _ = rf.find_recurring(txs)
    assert out[0].name == "Spotify"
    assert out[0].cadence == "monthly"


def test_report_and_csv_summary(tmp_path=None):
    import tempfile, os
    txs = rf.parse_csv_text(COOP_CSV, "coop.csv")
    out, money_in, transfers = rf.find_recurring(txs)
    report = rf.build_report(out, money_in, transfers, 1, len(txs), [])
    assert "Netflix" in report and "/month equivalent" in report
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "summary.csv")
        rf.write_csv_summary(path, out, money_in, transfers)
        assert "Netflix,monthly" in Path(path).read_text()


def test_real_layout_moneyout_sidebar_footer():
    # Headers extract as Moneyout/Moneyin; sidebar + footer small
    # print merge around the table; boilerplate mentions 2007.
    page = [
        [(20, 825, "We issue our cards since 2007")],
        [(150, 820, "Statement 28 April 2026 to 27 May 2026")],
        [(20, 800, "Summary"), (150, 800, "Date"),
         (220, 800, "Description"), (400, 800, "Moneyout"),
         (470, 800, "Moneyin"), (540, 800, "Balance")],
        [(20, 780, "Account name"), (150, 780, "28 April"),
         (220, 780, "BROUGHT FORWARD"), (545, 780, "136.01 OD")],
        [(20, 760, "Sort code 00-00-00"), (150, 760, "29 April"),
         (220, 760, "ACME PAYROLL LIMITED"),
         (475, 760, "2,000.00"), (545, 760, "1,863.99")],
        [(20, 740, "Page number 1 of 1"), (150, 740, "30 April"),
         (220, 740, "TESCO STORES"),
         (415, 740, "25.00"), (545, 740, "1,838.99")],
        [(20, 720, "S"), (545, 720, "1,838.99")],
        [(20, 700, "Statement closing balance 1,838.99 S"),
         (150, 700, "Abbreviations: S Sub Total (Intermediate Balance)")],
        [(150, 680, "Details of overdraft interest rates overleaf. "
                    "1 May FAKE SHOP 999.99")],
    ]
    parsed = rf.parse_pdf_statement(make_positioned_pdf([page]))
    assert [(t.date, t.description, t.amount)
            for t in parsed.transactions] == [
        (date(2026, 4, 29), "ACME PAYROLL LIMITED", 2000.00),
        (date(2026, 4, 30), "TESCO STORES", -25.00),
    ]
    assert parsed.closing_balance == 1838.99
    assert parsed.warnings == []


def test_months_filter_and_range_report():
    import contextlib, io, tempfile, os
    files = []
    with tempfile.TemporaryDirectory() as tmp:
        # Ancient statements (2020) + recent (2026): default 18-month
        # window must exclude the ancient recurring item.
        for year in (2020, 2026):
            balance = 1000.00
            for month in (1, 2, 3):
                rows = [(1, "DIRECT DEBIT NETFLIX.COM", -10.99),
                        (25, "ACME PAYROLL LIMITED", 2500.00)]
                if year == 2020:
                    rows.append((5, "DIRECT DEBIT ANCIENT GYM", -30.00))
                pdf, balance = coop_statement(year, month, rows,
                                              opening=balance)
                path = os.path.join(tmp, f"{year}-{month}.pdf")
                Path(path).write_bytes(pdf)
                files.append(path)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert rf.main(files) == 0
        report = buf.getvalue()
        assert "Netflix" in report
        assert "Ancient Gym" not in report
        assert "last 18 months" in report
        assert "of 15 transactions" in report
        assert "3 of 6 files in range" in report

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert rf.main(files + ["--months", "0"]) == 0
        assert "Ancient Gym" in buf.getvalue()

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert rf.main(files + ["--since", "2026-02-01"]) == 0
        report = buf.getvalue()
        assert "--since" in report and "Ancient Gym" not in report


def test_warnings_aggregated_and_truncated():
    warnings = [f"stmt{i}.pdf: no transactions parsed" for i in range(50)]
    warnings += [f"s{i}.pdf: 20 line(s) looked like transactions but "
                 f"couldn't be parsed and were NOT imported."
                 for i in range(5)]
    warnings.append("x.pdf: Balance doesn't chain at 2026-01-01 '"
                    + "Y" * 500 + "': expected £1.00")
    lines = rf.summarise_warnings(warnings)
    text = "\n".join(lines)
    assert "50 file(s) with no transactions parsed" in text
    assert "100 unparsed transaction-like line(s) across 5 file(s)" in text
    assert len(lines) < 15
    assert all(len(line) < 200 for line in lines)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:
                failures += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failures else 0)
