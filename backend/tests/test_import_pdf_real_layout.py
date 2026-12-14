"""Real Co-op layout quirks — synthetic only, no real statement data.

Structural facts from a real run: headers extract as 'Moneyout' /
'Moneyin' (no space), the Summary sidebar (sort code, page number,
statement closing balance, account name, IBAN) and footer small
print ('Abbreviations: S Sub Total...', boilerplate mentioning
2007) merge into transaction lines. All names/amounts invented.
"""
from datetime import date

from budget.backend.pdf_statement import parse_pdf_statement, parse_statement_text
from budget.backend.tests.test_import_pdf_columns import make_positioned_pdf


def sized_pdf(pages):
    """make_positioned_pdf variant with per-fragment font size.

    Rows are lists of (x, y, size, text).
    """
    def esc(s):
        return s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    objects, page_nums, content_nums = [], [], []
    next_num = 4
    for rows in pages:
        stream = []
        for row in rows:
            for x, y, size, text in row:
                stream.append(
                    f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm ({esc(text)}) Tj ET")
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


# Sidebar at x=20 in 7pt, table at 10pt, headers with no space,
# footer small print below the sub-total.
REAL_LAYOUT_PAGE = [
    [(20, 825, 7, "We issue our cards since 2007")],
    [(150, 820, 10, "Statement 28 April 2026 to 27 May 2026")],
    [(20, 800, 10, "Summary"), (150, 800, 10, "Date"),
     (220, 800, 10, "Description"), (400, 800, 10, "Moneyout"),
     (470, 800, 10, "Moneyin"), (540, 800, 10, "Balance")],
    [(20, 780, 7, "Account name"), (150, 780, 10, "28 April"),
     (220, 780, 10, "BROUGHT FORWARD"), (545, 780, 10, "136.01 OD")],
    [(20, 760, 7, "Sort code 00-00-00"), (150, 760, 10, "29 April"),
     (220, 760, 10, "ACME PAYROLL LIMITED"),
     (475, 760, 10, "2,000.00"), (545, 760, 10, "1,863.99")],
    [(20, 740, 7, "Page number 1 of 1"), (150, 740, 10, "30 April"),
     (220, 740, 10, "TESCO STORES"),
     (415, 740, 10, "25.00"), (545, 740, 10, "1,838.99")],
    [(150, 720, 10, "1 May"), (220, 720, 10, "CARD PAYMENT COFFEE SHOP")],
    [(220, 705, 10, "HIGH STREET"), (415, 705, 10, "4.50"),
     (545, 705, 10, "1,834.49")],
    [(20, 685, 10, "S"), (545, 685, 10, "1,834.49")],
    [(20, 665, 7, "Statement closing balance 1,834.49 S"),
     (150, 665, 7, "Abbreviations: S Sub Total (Intermediate Balance) "
                    "OD Overdrawn Balance")],
    [(150, 645, 7, "Details of overdraft interest rates are shown "
                    "overleaf. 2 May FAKE SHOP 999.99")],
    [(150, 625, 7, "Important Information: deposits are eligible for "
                    "the Financial Services Compensation Scheme")],
]


class TestRealLayoutPositioned:
    def test_moneyout_moneyin_headers_and_sidebar_footer(self):
        parsed = parse_pdf_statement(sized_pdf([REAL_LAYOUT_PAGE]))
        assert [(tx.date, tx.description, tx.amount)
                for tx in parsed.transactions] == [
            (date(2026, 4, 29), "ACME PAYROLL LIMITED", 2000.00),
            (date(2026, 4, 30), "TESCO STORES", -25.00),
            (date(2026, 5, 1), "CARD PAYMENT COFFEE SHOP HIGH STREET",
             -4.50),
        ]
        assert parsed.opening_balance == -136.01
        assert parsed.closing_balance == 1834.49
        assert parsed.warnings == []
        assert parsed.unparsed_lines == []
        for tx in parsed.transactions:
            assert "Abbreviations" not in tx.description
            assert "Sort code" not in tx.description
            assert len(tx.description) <= 120


class TestRealLayoutText:
    def test_giant_merged_line_and_footer(self):
        parsed = parse_statement_text(["\n".join([
            "We issue our cards since 2007",
            "Statement 28 April 2026 to 27 May 2026",
            "Summary Date Description Moneyout Moneyin Balance",
            "Account name 28 April BROUGHT FORWARD 136.01 OD",
            "29 April ACME PAYROLL LIMITED 2,000.00 1,863.99",
            # Transaction merged with sidebar/footer boilerplate.
            ":33 30 April TESCO STORES 25.00 1,838.99 S Moneyout "
            "Moneyin Nil Sort code 00-00-00 Page number 1 of 1 "
            "Abbreviations: S Sub Total (Intermediate Balance) "
            "OD Overdrawn Balance. Statement closing balance "
            "1,838.99 S Account name EXAMPLE",
            "Details of overdraft interest rates are shown overleaf.",
            "1 May FAKE SHOP 999.99 838.99",
            "Important Information about compensation since 2007",
        ])])
        assert [(tx.date, tx.description, tx.amount)
                for tx in parsed.transactions] == [
            (date(2026, 4, 29), "ACME PAYROLL LIMITED", 2000.00),
            (date(2026, 4, 30), "TESCO STORES", -25.00),
        ]
        assert parsed.closing_balance == 1838.99
        assert all(len(w) < 220 for w in parsed.warnings)
        assert all("Abbreviations" not in tx.description
                   for tx in parsed.transactions)

    def test_warnings_never_dump_giant_lines(self):
        giant = "X" * 500
        parsed = parse_statement_text(["\n".join([
            "Statement 1 January 2026 to 31 January 2026",
            "Date Description Moneyout Moneyin Balance",
            f"2 January {giant} 10.00 90.00",
            "3 January SHOP 5.00 200.00",
        ])])
        assert all(len(w) < 220 for w in parsed.warnings)
        assert all(len(line) < 120 for line in parsed.unparsed_lines)
        assert all(len(tx.description) <= 120
                   for tx in parsed.transactions)


class TestMergedRowFragments:
    def test_whole_row_in_one_fragment(self):
        page = [
            [(150, 820, 10, "Statement 28 April 2026 to 27 May 2026")],
            [(20, 800, 10, "Summary"), (150, 800, 10, "Date"),
             (220, 800, 10, "Description"), (400, 800, 10, "Moneyout"),
             (470, 800, 10, "Moneyin"), (540, 800, 10, "Balance")],
            [(150, 780, 10, "28 April BROUGHT FORWARD 136.01 OD")],
            [(150, 760, 10, "29 April ACME PAYROLL LIMITED "
                            "2,000.00 1,863.99")],
            [(150, 740, 10, "30 April TESCO STORES 25.00 1,838.99")],
        ]
        parsed = parse_pdf_statement(sized_pdf([page]))
        assert [(tx.date, tx.description, tx.amount)
                for tx in parsed.transactions] == [
            (date(2026, 4, 29), "ACME PAYROLL LIMITED", 2000.00),
            (date(2026, 4, 30), "TESCO STORES", -25.00),
        ]
