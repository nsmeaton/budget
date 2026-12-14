"""Tests for multi-file import — synthetic statements only."""
from budget.backend.models import Account, Transaction
from budget.backend.tests.test_import_pdf import COOP_PAGE, make_pdf

FEB_PAGE = [
    "The Co-operative Bank",
    "Statement 1 February 2026 to 28 February 2026",
    "Date Description Money out Money in Balance",
    "Balance brought forward 2,890.00",
    "02 Feb 26 TESCO STORES 30.00 2,860.00",
    "03 Feb 26 SALARY ACME LTD 2,000.00 4,860.00",
    "S 4,860.00",
]

# Overlaps COOP_PAGE: the 02 Jan Tesco row repeats, plus one new row.
OVERLAP_PAGE = [
    "Date Description Money out Money in Balance",
    "Balance brought forward 1,000.00",
    "02 Jan 26 TESCO STORES 25.00 975.00",
    "20 Jan 26 ALDI 15.00 960.00",
    "S 960.00",
]

CSV_TEXT = (
    "Date,Description,Money Out,Money In,Balance\n"
    "2026-03-02,COFFEE SHOP,4.50,,4855.50\n"
    "2026-03-03,REFUND,,10.00,4865.50\n"
)


def _account(db):
    acct = Account(bank_name="Co-op", account_name="Current")
    db.add(acct)
    db.commit()
    return acct


def _pdf(name, page):
    return ("files", (name, make_pdf([page]), "application/pdf"))


class TestMultiPreview:
    def test_multi_pdf_preview_combined(self, client, auth_headers):
        resp = client.post(
            "/api/import/preview",
            files=[_pdf("jan.pdf", COOP_PAGE), _pdf("feb.pdf", FEB_PAGE)],
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["file_type"] == "pdf"
        assert data["total_rows"] == 6
        assert len(data["pdf_rows"]) == 6
        assert {r["source_file"] for r in data["pdf_rows"]} == \
            {"jan.pdf", "feb.pdf"}
        summaries = {f["filename"]: f for f in data["files"]}
        assert summaries["jan.pdf"]["total_rows"] == 4
        assert summaries["jan.pdf"]["date_from"] == "2026-01-02"
        assert summaries["jan.pdf"]["date_to"] == "2026-01-07"
        assert summaries["feb.pdf"]["total_rows"] == 2
        assert summaries["feb.pdf"]["error"] is None

    def test_bad_file_excluded_not_fatal(self, client, auth_headers):
        resp = client.post(
            "/api/import/preview",
            files=[
                _pdf("jan.pdf", COOP_PAGE),
                ("files", ("blank.pdf", make_pdf([["Hello"]]),
                           "application/pdf")),
                ("files", ("notes.txt", b"\xff\xfe not a csv",
                           "text/plain")),
            ],
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["total_rows"] == 4
        summaries = {f["filename"]: f for f in data["files"]}
        assert summaries["jan.pdf"]["error"] is None
        assert summaries["blank.pdf"]["error"]
        assert summaries["notes.txt"]["error"]

    def test_mixed_pdf_csv_preview(self, client, auth_headers):
        resp = client.post(
            "/api/import/preview",
            files=[
                _pdf("jan.pdf", COOP_PAGE),
                ("files", ("mar.csv", CSV_TEXT.encode(), "text/csv")),
            ],
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["file_type"] == "mixed"
        assert data["total_rows"] == 6
        assert data["headers"][0] == "Date"
        summaries = {f["filename"]: f for f in data["files"]}
        assert summaries["mar.csv"]["file_type"] == "csv"
        assert summaries["mar.csv"]["date_from"] == "2026-03-02"

    def test_too_many_files_rejected(self, client, auth_headers):
        files = [_pdf(f"s{i}.pdf", COOP_PAGE) for i in range(151)]
        resp = client.post("/api/import/preview", files=files,
                           headers=auth_headers)
        assert resp.status_code == 400
        assert "150" in resp.json()["detail"]


class TestMultiProcess:
    def test_multi_pdf_import_one_batch(self, client, auth_headers,
                                        db_session):
        acct = _account(db_session)
        resp = client.post(
            "/api/import/process",
            files=[_pdf("jan.pdf", COOP_PAGE), _pdf("feb.pdf", FEB_PAGE)],
            data={"account_id": acct.id},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["imported"] == 6
        assert data["duplicates_flagged"] == 0
        per_file = {f["filename"]: f for f in data["files"]}
        assert per_file["jan.pdf"]["imported"] == 4
        assert per_file["feb.pdf"]["imported"] == 2
        assert db_session.query(Transaction).count() == 6

    def test_same_file_twice_dedupes_within_batch(
            self, client, auth_headers, db_session):
        acct = _account(db_session)
        resp = client.post(
            "/api/import/process",
            files=[_pdf("jan.pdf", COOP_PAGE), _pdf("jan-copy.pdf", COOP_PAGE)],
            data={"account_id": acct.id},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["imported"] == 4
        assert data["duplicates_flagged"] == 4
        assert all(d["source_file"] == "jan-copy.pdf"
                   for d in data["duplicate_candidates"])
        assert db_session.query(Transaction).count() == 4

    def test_overlapping_statements_dedupe(self, client, auth_headers,
                                            db_session):
        acct = _account(db_session)
        resp = client.post(
            "/api/import/process",
            files=[_pdf("jan.pdf", COOP_PAGE),
                   _pdf("overlap.pdf", OVERLAP_PAGE)],
            data={"account_id": acct.id},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["imported"] == 5  # 4 + 1 new, 1 cross-file duplicate
        assert data["duplicates_flagged"] == 1
        assert data["duplicate_candidates"][0]["source_file"] == "overlap.pdf"

    def test_bad_file_in_batch_still_imports_rest(
            self, client, auth_headers, db_session):
        acct = _account(db_session)
        resp = client.post(
            "/api/import/process",
            files=[
                _pdf("jan.pdf", COOP_PAGE),
                ("files", ("blank.pdf", make_pdf([["Hello"]]),
                           "application/pdf")),
            ],
            data={"account_id": acct.id},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["imported"] == 4
        per_file = {f["filename"]: f for f in data["files"]}
        assert per_file["blank.pdf"]["error"]
        assert per_file["blank.pdf"]["imported"] == 0

    def test_mixed_pdf_csv_import(self, client, auth_headers, db_session):
        acct = _account(db_session)
        resp = client.post(
            "/api/import/process",
            files=[
                _pdf("jan.pdf", COOP_PAGE),
                ("files", ("mar.csv", CSV_TEXT.encode(), "text/csv")),
            ],
            data={
                "account_id": acct.id,
                "date_column": 0, "description_column": 1,
                "debit_column": 2, "credit_column": 3,
                "balance_column": 4, "date_format": "YYYY-MM-DD",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["imported"] == 6
        assert db_session.query(Transaction).count() == 6

    def test_all_files_bad_400(self, client, auth_headers, db_session):
        acct = _account(db_session)
        resp = client.post(
            "/api/import/process",
            files=[("files", ("blank.pdf", make_pdf([["Hello"]]),
                              "application/pdf"))],
            data={"account_id": acct.id},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "blank.pdf" in resp.json()["detail"]
