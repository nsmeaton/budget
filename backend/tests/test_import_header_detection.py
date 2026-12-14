"""Tests for header-row detection in CSV import.

Some banks (Co-op) put a title line above the real headers and a footer
line below the data. The preview must surface the real header row so the
mapping dropdowns get every column, and processing must skip the
preamble. All data here is synthetic.
"""
from budget.backend.models import Account, Transaction
from budget.backend.routers.import_csv import detect_header_row

COOP_STYLE_CSV = (
    "Statement for account ending 1234\n"
    "Date,Description,Type,Money In,Money Out,Balance\n"
    "02/01/2026,EXAMPLE SHOP,POS,,25.00,975.00\n"
    "03/01/2026,EXAMPLE PAYMENT,FPI,100.00,,1075.00\n"
    "Produced on 14/12/2026\n"
).encode("utf-8")


def test_detect_header_row_skips_title_line():
    rows = [
        ["Statement for account ending 1234"],
        ["Date", "Description", "Type", "Money In", "Money Out", "Balance"],
        ["02/01/2026", "EXAMPLE SHOP", "POS", "", "25.00", "975.00"],
    ]
    assert detect_header_row(rows) == 1


def test_detect_header_row_plain_csv():
    rows = [["Date", "Description", "Amount"], ["02/01/2026", "X", "-1.00"]]
    assert detect_header_row(rows) == 0


def test_detect_header_row_none_when_no_headers():
    rows = [["02/01/2026", "EXAMPLE SHOP", "-25.00"]]
    assert detect_header_row(rows) is None


def test_preview_surfaces_real_headers(client, auth_headers):
    resp = client.post(
        "/api/import/preview",
        files={"file": ("coop.csv", COOP_STYLE_CSV, "text/csv")},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["headers"] == [
        "Date", "Description", "Type", "Money In", "Money Out", "Balance",
    ]
    assert data["rows"][0][1] == "EXAMPLE SHOP"


def test_process_imports_past_title_and_footer(client, auth_headers, db_session):
    acct = Account(bank_name="TestBank", account_name="Current")
    db_session.add(acct)
    db_session.commit()

    resp = client.post(
        "/api/import/process",
        files={"file": ("coop.csv", COOP_STYLE_CSV, "text/csv")},
        data={
            "account_id": str(acct.id),
            "date_column": "0",
            "description_column": "1",
            "credit_column": "3",
            "debit_column": "4",
            "balance_column": "5",
            "date_format": "DD/MM/YYYY",
            "has_header": "true",
            "save_profile": "false",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["imported"] == 2

    txs = (
        db_session.query(Transaction)
        .filter(Transaction.account_id == acct.id)
        .order_by(Transaction.date)
        .all()
    )
    assert [tx.amount for tx in txs] == [-25.00, 100.00]
