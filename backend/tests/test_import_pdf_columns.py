"""Column-position PDF parsing — synthetic Co-op layout only.

Real header layout (from Nick, headers only):
Summary | Date | Description | Money out | Money in | Balance, with a
dated 'BROUGHT FORWARD ... OD' opening row. All amounts invented.
"""
from datetime import date

from budget.backend.models import Account, Transaction
from budget.backend.pdf_statement import parse_pdf_statement, parse_statement_text


def make_positioned_pdf(pages):
    """Minimal PDF with absolutely-positioned text fragments.

    pages: list of pages; each page is a list of rows; each row is a
    list of (x, y, text) fragments.
    """
    def esc(s):
        return s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")

    objects = []
    page_nums, content_nums = [], []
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


# Column x positions mirroring the real layout proportions.
HEADER = [(20, 800, "Summary"), (150, 800, "Date"),
          (220, 800, "Description"), (400, 800, "Money out"),
          (470, 800, "Money in"), (540, 800, "Balance")]

COOP_POSITIONED_PAGE = [
    [(20, 820, "Statement 28 April 2026 to 27 May 2026")],
    HEADER,
    [(20, 780, "Account name"), (150, 780, "28 April"),
     (220, 780, "BROUGHT FORWARD"), (545, 780, "136.01 OD")],
    [(150, 760, "29 April"), (220, 760, "ACME PAYROLL LIMITED"),
     (475, 760, "2,000.00"), (545, 760, "1,863.99")],
    [(150, 740, "30 April"), (220, 740, "TESCO STORES"),
     (415, 740, "25.00"), (545, 740, "1,838.99")],
    [(150, 720, "1 May"), (220, 720, "CARD PAYMENT COFFEE SHOP")],
    [(220, 705, "HIGH STREET BRANCH"), (415, 705, "4.50"),
     (545, 705, "1,834.49")],
    [(150, 685, "2 May"), (220, 685, "CARRIED FORWARD"),
     (545, 685, "1,834.49")],
]


class TestColumnParsing:
    def test_salary_credit_in_money_in_column(self):
        parsed = parse_pdf_statement(make_positioned_pdf([COOP_POSITIONED_PAGE]))
        amounts = [(tx.date, tx.description, tx.amount, tx.balance)
                   for tx in parsed.transactions]
        assert amounts == [
            (date(2026, 4, 29), "ACME PAYROLL LIMITED", 2000.00, 1863.99),
            (date(2026, 4, 30), "TESCO STORES", -25.00, 1838.99),
            (date(2026, 5, 1), "CARD PAYMENT COFFEE SHOP HIGH STREET BRANCH",
             -4.50, 1834.49),
        ]
        assert parsed.warnings == []
        assert parsed.unparsed_lines == []
        assert not any(tx.direction_uncertain for tx in parsed.transactions)

    def test_brought_forward_od_seeds_chain_not_a_transaction(self):
        parsed = parse_pdf_statement(make_positioned_pdf([COOP_POSITIONED_PAGE]))
        assert parsed.opening_balance == -136.01
        assert parsed.closing_balance == 1834.49
        assert all("FORWARD" not in tx.description
                   for tx in parsed.transactions)

    def test_split_money_header_fragments(self):
        page = [list(row) for row in COOP_POSITIONED_PAGE]
        page[1] = [(20, 800, "Summary"), (150, 800, "Date"),
                   (220, 800, "Description"), (400, 800, "Money"),
                   (432, 800, "out"), (470, 800, "Money"),
                   (502, 800, "in"), (540, 800, "Balance")]
        parsed = parse_pdf_statement(make_positioned_pdf([page]))
        assert [tx.amount for tx in parsed.transactions] == \
            [2000.00, -25.00, -4.50]

    def test_column_chain_disagreement_warns_and_flags(self):
        # Credit sits in Money in, but balance drops by that amount:
        # column wins, row flagged, warning issued.
        page = [
            [(20, 820, "Statement 28 April 2026 to 27 May 2026")],
            HEADER,
            [(150, 780, "28 April"), (220, 780, "BROUGHT FORWARD"),
             (545, 780, "1,000.00")],
            [(150, 760, "29 April"), (220, 760, "MYSTERY PAYMENT"),
             (475, 760, "100.00"), (545, 760, "900.00")],
        ]
        parsed = parse_pdf_statement(make_positioned_pdf([page]))
        assert parsed.transactions[0].amount == 100.00
        assert parsed.transactions[0].direction_uncertain is True
        assert any("disagree" in w for w in parsed.warnings)


class TestTextFallback:
    def test_dated_brought_forward_od_seeds_chain(self):
        parsed = parse_statement_text(["\n".join([
            "Statement 28 April 2026 to 27 May 2026",
            "Summary Date Description Money out Money in Balance",
            "Account name 28 April BROUGHT FORWARD 136.01 OD",
            "29 April ACME PAYROLL LIMITED 2,000.00 1,863.99",
            "30 April TESCO STORES 25.00 1,838.99",
        ])])
        assert parsed.opening_balance == -136.01
        assert [tx.amount for tx in parsed.transactions] == [2000.00, -25.00]
        assert all("FORWARD" not in tx.description
                   for tx in parsed.transactions)
        assert parsed.warnings == []

    def test_guessed_direction_flagged_uncertain(self):
        parsed = parse_statement_text(["\n".join([
            "Statement 1 January 2026 to 31 January 2026",
            "Date Description Money out Money in Balance",
            "02 Jan 26 ACME PAYROLL LIMITED 2,000.00 2,000.00",
        ])])
        assert parsed.transactions[0].direction_uncertain is True
        assert any("Direction guessed" in w for w in parsed.warnings)


class TestFlipEndpoint:
    def _account(self, db):
        acct = Account(bank_name="Co-op", account_name="Current")
        db.add(acct)
        db.commit()
        return acct

    def test_preview_row_index_and_process_flip(self, client, auth_headers,
                                                db_session):
        acct = self._account(db_session)
        pdf = make_positioned_pdf([COOP_POSITIONED_PAGE])
        resp = client.post(
            "/api/import/preview",
            files={"file": ("statement.pdf", pdf, "application/pdf")},
            headers=auth_headers)
        assert resp.status_code == 200, resp.text
        rows = resp.json()["pdf_rows"]
        assert [r["row_index"] for r in rows] == [0, 1, 2]
        assert rows[0]["amount"] == 2000.00
        assert rows[0]["direction_uncertain"] is False

        # Flip the Tesco row (index 1) to money in.
        resp = client.post(
            "/api/import/process",
            files={"file": ("statement.pdf", pdf, "application/pdf")},
            data={"account_id": acct.id, "pdf_flip_rows": "[1]"},
            headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["imported"] == 3
        txs = {tx.description: tx for tx in db_session.query(Transaction)}
        assert txs["ACME PAYROLL LIMITED"].amount == 2000.00
        assert txs["ACME PAYROLL LIMITED"].direction == "in"
        assert txs["TESCO STORES"].amount == 25.00
        assert txs["TESCO STORES"].direction == "in"
