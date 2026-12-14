"""Tests for PDF statement import — synthetic Co-op-style statements only."""
from datetime import date

from budget.backend.models import Account, Transaction
from budget.backend.pdf_statement import parse_pdf_statement, parse_statement_text


def make_pdf(pages):
    """Hand-built minimal PDF: one Helvetica text line per row.

    pages: list of lists of strings. No real bank data anywhere.
    """
    objects = []  # (num, bytes)

    def esc(s):
        return s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")

    page_nums = []
    content_nums = []
    next_num = 4  # 1 catalog, 2 pages, 3 font
    for lines in pages:
        stream = ["BT /F1 10 Tf 40 800 Td 14 TL"]
        for i, line in enumerate(lines):
            if i:
                stream.append("T*")
            stream.append(f"({esc(line)}) Tj")
        stream.append("ET")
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
    size = next_num
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for num in range(1, size):
        out += b"%010d 00000 n \n" % offsets[num]
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF"
            % (size, xref))
    return bytes(out)


COOP_PAGE = [
    "The Co-operative Bank",
    "Statement 1 January 2026 to 31 January 2026",
    "Date Description Money out Money in Balance",
    "Balance brought forward 1,000.00",
    "02 Jan 26 TESCO STORES 25.00 975.00",
    "03 Jan 26 SALARY ACME LTD 2,000.00 2,975.00",
    "05 Jan 26 DIRECT DEBIT",
    "BRITISH GAS ENERGY 80.50 2,894.50",
    "07 Jan 26 CARD PAYMENT COFFEE SHOP",
    "HIGH STREET BRANCH 4.50 2,890.00",
    "S 2,890.00",
]


class TestParser:
    def test_basic_parse_signs_from_balance_chain(self):
        parsed = parse_pdf_statement(make_pdf([COOP_PAGE]))
        amounts = [(tx.date, tx.amount, tx.balance) for tx in parsed.transactions]
        assert amounts == [
            (date(2026, 1, 2), -25.00, 975.00),
            (date(2026, 1, 3), 2000.00, 2975.00),
            (date(2026, 1, 5), -80.50, 2894.50),
            (date(2026, 1, 7), -4.50, 2890.00),
        ]
        assert parsed.warnings == []
        assert parsed.unparsed_lines == []

    def test_wrapped_description(self):
        parsed = parse_pdf_statement(make_pdf([COOP_PAGE]))
        assert parsed.transactions[3].description == \
            "CARD PAYMENT COFFEE SHOP HIGH STREET BRANCH"

    def test_subtotal_lines_skipped(self):
        page = COOP_PAGE[:-1] + ["OD/S 2,890.00"]
        parsed = parse_pdf_statement(make_pdf([page]))
        assert len(parsed.transactions) == 4
        assert all("S" != tx.description for tx in parsed.transactions)

    def test_balance_chain_warning(self):
        page = list(COOP_PAGE)
        page[5] = "03 Jan 26 SALARY ACME LTD 2,000.00 2,900.00"  # wrong balance
        parsed = parse_pdf_statement(make_pdf([page]))
        assert any("doesn't chain" in w for w in parsed.warnings)

    def test_multi_page(self):
        page2 = [
            "Date Description Money out Money in Balance",
            "10 Jan 26 ALDI 15.00 2,875.00",
            "Balance carried forward 2,875.00",
        ]
        parsed = parse_pdf_statement(make_pdf([COOP_PAGE, page2]))
        assert len(parsed.transactions) == 5
        assert parsed.transactions[-1].amount == -15.00
        assert parsed.warnings == []

    def test_unparsed_line_reported_not_imported(self):
        page = COOP_PAGE[:-1] + ["09 Jan 26 MYSTERY ENTRY", "S 2,890.00"]
        parsed = parse_pdf_statement(make_pdf([page]))
        assert len(parsed.transactions) == 4
        assert len(parsed.unparsed_lines) == 1
        assert any("NOT imported" in w for w in parsed.warnings)

    def test_no_text_layer_warns(self):
        parsed = parse_statement_text(["", "  "])
        assert parsed.transactions == []
        assert any("scanned" in w for w in parsed.warnings)

    def test_three_amount_columns(self):
        parsed = parse_statement_text([ "\n".join([
            "Balance brought forward 500.00",
            "02/01/2026 TESCO 25.00 0.00 475.00",
            "03/01/2026 REFUND 0.00 10.00 485.00",
        ])])
        assert [tx.amount for tx in parsed.transactions] == [-25.00, 10.00]

    def test_overdrawn_od_marker(self):
        parsed = parse_statement_text(["\n".join([
            "Balance brought forward 10.00",
            "02 Jan 2026 TESCO 25.00 15.00 OD",
            "OD/S 15.00",
        ])])
        assert parsed.transactions[0].amount == -25.00
        assert parsed.transactions[0].balance == -15.00
        assert parsed.warnings == []


class TestEndpoints:
    def _account(self, db):
        acct = Account(bank_name="Co-op", account_name="Current")
        db.add(acct)
        db.commit()
        return acct

    def test_preview_pdf(self, client, auth_headers, db_session):
        resp = client.post(
            "/api/import/preview",
            files={"file": ("statement.pdf", make_pdf([COOP_PAGE]),
                            "application/pdf")},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["file_type"] == "pdf"
        assert data["total_rows"] == 4
        assert data["pdf_rows"][0]["amount"] == -25.00
        assert data["warnings"] == []

    def test_process_pdf_and_duplicates(self, client, auth_headers, db_session):
        acct = self._account(db_session)
        pdf = make_pdf([COOP_PAGE])
        for expected_imported, expected_dupes in [(4, 0), (0, 4)]:
            resp = client.post(
                "/api/import/process",
                files={"file": ("statement.pdf", pdf, "application/pdf")},
                data={"account_id": acct.id},
                headers=auth_headers,
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["imported"] == expected_imported
            assert data["duplicates_flagged"] == expected_dupes
        txs = db_session.query(Transaction).all()
        assert len(txs) == 4
        assert {tx.direction for tx in txs} == {"in", "out"}

    def test_process_pdf_no_transactions_400(self, client, auth_headers, db_session):
        acct = self._account(db_session)
        resp = client.post(
            "/api/import/process",
            files={"file": ("blank.pdf", make_pdf([["Hello"]]),
                            "application/pdf")},
            data={"account_id": acct.id},
            headers=auth_headers,
        )
        assert resp.status_code == 400


class TestStatementYear:
    """Year-less row dates must not inherit boilerplate years.

    Real Co-op statements mention 2007 in authorisation/copyright
    boilerplate before the period header; the old first-20xx rule
    dated every transaction 2007.
    """

    def test_boilerplate_2007_ignored_period_year_wins(self):
        page = [
            "The Co-operative Bank",
            "Authorised and regulated since 2007. Copyright 2007.",
            "Statement 28 April 2026 to 27 May 2026",
            "Date Description Money out Money in Balance",
            "28 April BROUGHT FORWARD 100.00",
            "29 April ACME PAYROLL 2,000.00 2,100.00",
            "30 April TESCO STORES 25.00 2,075.00",
            "S 2,075.00",
        ]
        parsed = parse_pdf_statement(make_pdf([page]))
        assert [tx.date for tx in parsed.transactions] == [
            date(2026, 4, 29), date(2026, 4, 30)]

    def test_dec_jan_crossover_years(self):
        page = [
            "Copyright 2007 The Co-operative Bank",
            "Statement 20 December 2025 to 19 January 2026",
            "Date Description Money out Money in Balance",
            "20 December BROUGHT FORWARD 500.00",
            "22 December TESCO STORES 25.00 475.00",
            "05 January ACME PAYROLL 2,000.00 2,475.00",
            "S 2,475.00",
        ]
        parsed = parse_pdf_statement(make_pdf([page]))
        assert [tx.date for tx in parsed.transactions] == [
            date(2025, 12, 22), date(2026, 1, 5)]

    def test_no_period_header_most_frequent_plausible_year(self):
        page = [
            "Copyright 2007",
            "Statement date 31 May 2026",
            "Your statement for May 2026",
            "Date Description Money out Money in Balance",
            "28 May BROUGHT FORWARD 100.00",
            "29 May TESCO STORES 25.00 75.00",
            "S 75.00",
        ]
        parsed = parse_pdf_statement(make_pdf([page]))
        assert [tx.date for tx in parsed.transactions] == [date(2026, 5, 29)]
