"""Extended trends + dashboard account filtering — synthetic data only."""
from datetime import date

import pytest

from budget.backend.models import (
    Account, Category, CategoryGroup, RecurringPayment, Transaction,
)


def _account(db, bank, name):
    acct = Account(bank_name=bank, account_name=name)
    db.add(acct)
    db.flush()
    return acct


def _category(db, name, group_name="Household"):
    grp = db.query(CategoryGroup).filter_by(name=group_name).first()
    if grp is None:
        grp = CategoryGroup(name=group_name)
        db.add(grp)
        db.flush()
    cat = Category(group_id=grp.id, name=name, default_tier="Essential")
    db.add(cat)
    db.flush()
    return cat


def _tx(db, acct, dt, desc, amount, category_id=None, tier="Essential",
        direction="out", recurring_payment_id=None):
    tx = Transaction(
        account_id=acct.id, date=dt, description=desc, amount=amount,
        direction=direction, flow_type="spending" if direction == "out" else "income",
        tier=tier, category_id=category_id,
        recurring_payment_id=recurring_payment_id,
    )
    db.add(tx)
    db.flush()
    return tx


@pytest.fixture
def two_accounts(db_session, test_user):
    coop = _account(db_session, "Co-Op", "Main")
    monzo = _account(db_session, "Monzo", "Current")
    groceries = _category(db_session, "Groceries")
    bills = _category(db_session, "Bills")
    eating = _category(db_session, "Eating Out", "Lifestyle")
    # 14 months of groceries on Co-op, rising in the last month
    for i in range(14):
        year = 2024 + (i // 12)
        month = (i % 12) + 1
        amount = -300.0 if i < 13 else -450.0
        _tx(db_session, coop, date(year, month, 10), "SUPERMARKET",
            amount, category_id=groceries.id)
    # Bills on Co-op, eating out on Monzo
    for month in (1, 2):
        _tx(db_session, coop, date(2025, month, 14), "DD COUNCIL TAX",
            -180.0, category_id=bills.id)
        _tx(db_session, monzo, date(2025, month, 20), "RESTAURANT",
            -60.0, category_id=eating.id, tier="Discretionary")
    db_session.commit()
    return coop, monzo, groceries, bills, eating


class TestExtendedTrends:
    def test_all_categories_not_just_top5(self, client, auth_headers, two_accounts):
        resp = client.get("/api/trends?date_from=2024-01-01&date_to=2025-02-28",
                          headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        names = {c["category_name"] for c in data["category_trends"]}
        assert names == {"Groceries", "Bills", "Eating Out"}
        assert len(data["months"]) == 14
        groceries = next(c for c in data["category_trends"]
                         if c["category_name"] == "Groceries")
        assert len(groceries["data"]) == 14
        assert groceries["total"] == 300.0 * 13 + 450.0

    def test_rolling_averages_and_movers(self, client, auth_headers, two_accounts):
        resp = client.get("/api/trends?date_from=2024-01-01&date_to=2025-02-28",
                          headers=auth_headers)
        data = resp.json()
        groceries = next(c for c in data["category_trends"]
                         if c["category_name"] == "Groceries")
        last = groceries["data"][-1]
        assert last["amount"] == 450.0
        assert last["rolling_3"] == round((300 + 300 + 450) / 3, 2)
        assert last["rolling_12"] == round((300 * 11 + 450) / 12, 2)
        assert groceries["mom_change"] == 150.0
        assert groceries["mom_change_pct"] == 50.0
        assert groceries["yoy_change"] == 150.0  # Feb 2025 vs Feb 2024
        assert data["mom_movers"][0]["category_name"] == "Groceries"
        assert "Groceries" in {m["category_name"] for m in data["yoy_movers"]}

    def test_account_filter(self, client, auth_headers, two_accounts):
        coop, monzo, *_ = two_accounts
        resp = client.get(
            f"/api/trends?date_from=2024-01-01&date_to=2025-02-28&account_id={monzo.id}",
            headers=auth_headers)
        data = resp.json()
        assert data["account_id"] == monzo.id
        names = {c["category_name"] for c in data["category_trends"]}
        assert names == {"Eating Out"}

        resp = client.get(
            f"/api/trends?date_from=2024-01-01&date_to=2025-02-28&account_id={coop.id}",
            headers=auth_headers)
        names = {c["category_name"] for c in resp.json()["category_trends"]}
        assert names == {"Groceries", "Bills"}

    def test_recurring_vs_one_off_split(self, client, auth_headers, two_accounts, db_session):
        coop, monzo, groceries, bills, eating = two_accounts
        rp = RecurringPayment(
            payee_key="COUNCIL TAX", display_name="Council Tax",
            account_id=coop.id, direction="out", cadence="monthly",
            status="confirmed", category_id=bills.id,
        )
        db_session.add(rp)
        db_session.flush()
        db_session.query(Transaction).filter(
            Transaction.description == "DD COUNCIL TAX"
        ).update({"recurring_payment_id": rp.id})
        db_session.commit()

        resp = client.get("/api/trends?date_from=2025-01-01&date_to=2025-02-28",
                          headers=auth_headers)
        bills_trend = next(c for c in resp.json()["category_trends"]
                           if c["category_name"] == "Bills")
        assert bills_trend["recurring_total"] == 360.0
        assert bills_trend["one_off_total"] == 0.0
        groceries_trend = next(c for c in resp.json()["category_trends"]
                               if c["category_name"] == "Groceries")
        assert groceries_trend["recurring_total"] == 0.0
        assert groceries_trend["one_off_total"] == groceries_trend["total"]


class TestDashboardAccountFilter:
    def test_dashboard_filtered_by_account(self, client, auth_headers, two_accounts):
        coop, monzo, *_ = two_accounts
        resp = client.get(
            f"/api/dashboard?date_from=2025-01-01&date_to=2025-12-31&account_id={monzo.id}",
            headers=auth_headers)
        assert resp.status_code == 200
        # Only Monzo eating out: 2 x £60 discretionary
        assert resp.json()["kpis"]["total_spending"] == 120.0

        resp = client.get("/api/dashboard?date_from=2025-01-01&date_to=2025-12-31",
                          headers=auth_headers)
        assert resp.json()["kpis"]["total_spending"] > 120.0
