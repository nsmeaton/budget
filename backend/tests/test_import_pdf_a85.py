"""Regression: /A85-filtered PDFs (real Co-op statements) crash pypdf 7.

pypdf 7 removed abbreviated stream filter names, so a statement whose
ToUnicode CMap stream uses /Filter /A85 raises DeprecationError in
extract_text. The pdfminer.six fallback must read it instead — text
and positioned fragments — and any unexpected parse exception must
exclude that one file from a batch, never 500 the preview/process.
All data synthetic.
"""
import base64
from datetime import date

from budget.backend.pdf_statement import (
    extract_positioned_pages, extract_text_pages, parse_pdf_statement,
)
from budget.backend.tests.test_import_pdf import COOP_PAGE, make_pdf
from budget.backend.tests.test_import_pdf_columns import COOP_POSITIONED_PAGE


def make_a85_positioned_pdf(pages):
    """Positioned-fragment PDF with ASCII85 content streams declared
    with the abbreviated /A85 filter name pypdf 7 rejects."""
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
        data = base64.a85encode("\n".join(stream).encode("latin-1")) + b"~>"
        content_nums.append(next_num)
        objects.append((next_num,
                        b"<< /Length %d /Filter /A85 >>\nstream\n%s\nendstream"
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


class TestA85Fallback:
    def test_pypdf_really_rejects_this_pdf(self):
        # Guards the regression test itself: if a future pypdf accepts
        # /A85 again, this fails loudly rather than silently passing
        # through the primary path.
        import io
        from pypdf import PdfReader
        pdf = make_a85_positioned_pdf([COOP_POSITIONED_PAGE])
        reader = PdfReader(io.BytesIO(pdf))
        try:
            reader.pages[0].extract_text()
        except Exception as exc:
            assert "A85" in str(exc)
        else:
            raise AssertionError("pypdf unexpectedly accepted /A85")

    def test_text_extraction_falls_back(self):
        pdf = make_a85_positioned_pdf([COOP_POSITIONED_PAGE])
        pages = extract_text_pages(pdf)
        assert "ACME PAYROLL LIMITED" in pages[0]
        assert "BROUGHT FORWARD" in pages[0]

    def test_positioned_extraction_falls_back_with_columns(self):
        pdf = make_a85_positioned_pdf([COOP_POSITIONED_PAGE])
        fragments = extract_positioned_pages(pdf)[0]
        texts = [f["text"] for f in fragments]
        assert "Money out" in texts
        assert "Money in" in texts
        assert "Balance" in texts
        salary = next(f for f in fragments if f["text"] == "2,000.00")
        money_in = next(f for f in fragments if f["text"] == "Money in")
        balance = next(f for f in fragments if f["text"] == "Balance")
        assert money_in["x"] - 15 <= salary["x"] < balance["x"]

    def test_statement_parses_salary_as_money_in(self):
        parsed = parse_pdf_statement(
            make_a85_positioned_pdf([COOP_POSITIONED_PAGE]))
        amounts = [(tx.date, tx.description, tx.amount)
                   for tx in parsed.transactions]
        assert amounts == [
            (date(2026, 4, 29), "ACME PAYROLL LIMITED", 2000.00),
            (date(2026, 4, 30), "TESCO STORES", -25.00),
            (date(2026, 5, 1),
             "CARD PAYMENT COFFEE SHOP HIGH STREET BRANCH", -4.50),
        ]
        assert parsed.opening_balance == -136.01
        assert not any(tx.direction_uncertain
                       for tx in parsed.transactions)


class TestBatchSurvivesUnexpectedParseError:
    def test_preview_excludes_crashing_file(self, client, auth_headers,
                                            monkeypatch):
        from budget.backend.routers import import_csv
        real_parse = import_csv.parse_pdf_statement

        def exploding(content):
            if b"EXPLODE" in content:
                raise RuntimeError("synthetic parser boom")
            return real_parse(content)

        monkeypatch.setattr(import_csv, "parse_pdf_statement", exploding)
        resp = client.post(
            "/api/import/preview",
            files=[
                ("files", ("jan.pdf", make_pdf([COOP_PAGE]),
                           "application/pdf")),
                ("files", ("bad.pdf", b"%PDF-1.4 EXPLODE",
                           "application/pdf")),
            ],
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["total_rows"] == 4
        summaries = {f["filename"]: f for f in data["files"]}
        assert summaries["jan.pdf"]["error"] is None
        assert "synthetic parser boom" in summaries["bad.pdf"]["error"]

    def test_preview_all_crashing_is_readable_400(self, client,
                                                  auth_headers, monkeypatch):
        from budget.backend.routers import import_csv

        def exploding(content):
            raise RuntimeError("synthetic parser boom")

        monkeypatch.setattr(import_csv, "parse_pdf_statement", exploding)
        resp = client.post(
            "/api/import/preview",
            files=[("files", ("bad.pdf", make_pdf([COOP_PAGE]),
                              "application/pdf"))],
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "synthetic parser boom" in resp.json()["detail"]
