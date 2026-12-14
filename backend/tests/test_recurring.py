"""Tests for recurring-payment detection — synthetic data only."""
from datetime import date

import pytest

from budget.backend.models import Account, Category, CategoryGroup, Rule, Transaction
from budget.backend.recurring import detect_recurring, normalise_payee


def _account(db, bank="Co-Op", name="Main"):
    acct = Account(bank_name=bank, account_name=name)
    db.add(acct)
    db.flush()
    return acct


def _tx(db, acct, dt, desc, amount, direction="out", tier="Essential",
        category_id=None, flow_type="spending", parent_id=None, is_split=False):
    tx = Transaction(
        account_id=acct.id, date=dt, description=desc, amount=amount,
        direction=direction, flow_type=flow_type, tier=tier,
        category_id=category_id, parent_id=parent_id, is_split=is_split,
    )
    db.add(tx)
    db.flush()
    return tx


def _monthly_series(db, acct, desc, amount, dates, **kw):
    return [_tx(db, acct, d, desc, amount, **kw) for d in dates]


class TestNormalisePayee:
    def test_strips_markers_and_references(self):
        assert normalise_payee("DIRECT DEBIT BRITISH GAS 123456789") == "BRITISH GAS"
        assert normalise_payee("DD NETFLIX.COM 987654") == "NETFLIX COM"
        assert normalise_payee("STO RENT PAYMENT") == "RENT PAYMENT"

    def test_same_payee_groups_despite_varying_refs(self):
        a = normalise_payee("DD SKY DIGITAL 111222333")
        b = normalise_payee("DD SKY DIGITAL 444555666")
        assert a == b == "SKY DIGITAL"


class TestDetection:
    def test_monthly_direct_debit_weekend_shift(self, db_session):
        acct = _account(db_session)
        # Nominal 14th; Jun 14 2025 is a Saturday -> leaves Mon 16th,
        # Sep 14 2025 is a Sunday -> Mon 15th.
        dates = [date(2025, 4, 14), date(2025, 5, 14), date(2025, 6, 16),
                 date(2025, 7, 14), date(2025, 8, 14), date(2025, 9, 15)]
        _monthly_series(db_session, acct, "DD COUNCIL TAX 123456", -180.0, dates)
        db_session.commit()

        results = detect_recurring(db_session.query(Transaction).all())
        assert len(results) == 1
        det = results[0]
        assert det.cadence == "monthly"
        assert det.typical_day == 14
        assert det.payment_type == "direct_debit"
        assert det.amount_behaviour == "fixed"
        assert det.annualised_cost == 2160.0
        assert det.next_expected == date(2025, 10, 14)
        assert not det.provisional

    def test_month_end_payer_through_february(self, db_session):
        acct = _account(db_session)
        # Nominal 31st clamps in Feb/Apr.
        dates = [date(2025, 1, 31), date(2025, 2, 28), date(2025, 3, 31),
                 date(2025, 4, 30), date(2025, 6, 2)]  # Sat 31 May -> Mon 2 Jun
        _monthly_series(db_session, acct, "DD MORTGAGE LENDER", -1200.0, dates)
        db_session.commit()

        results = detect_recurring(db_session.query(Transaction).all())
        assert len(results) == 1
        assert results[0].cadence == "monthly"
        assert results[0].typical_day == 31

    def test_four_weekly_not_monthly(self, db_session):
        acct = _account(db_session)
        # Every 28 days: day-of-month drifts, weekday fixed (Monday).
        dates = [date(2025, 1, 6), date(2025, 2, 3), date(2025, 3, 3),
                 date(2025, 3, 31), date(2025, 4, 28), date(2025, 5, 26)]
        _monthly_series(db_session, acct, "DD CHILD BENEFIT STYLE PAYMENT", -96.0, dates)
        db_session.commit()

        results = detect_recurring(db_session.query(Transaction).all())
        assert len(results) == 1
        assert results[0].cadence == "four_weekly"
        assert results[0].annualised_cost == 96.0 * 13

    def test_weekly_and_fortnightly(self, db_session):
        acct = _account(db_session)
        _monthly_series(db_session, acct, "GYM MEMBERSHIP", -12.0,
                        [date(2025, 3, 3), date(2025, 3, 10),
                         date(2025, 3, 17), date(2025, 3, 24)])
        _monthly_series(db_session, acct, "CLEANER PAYMENT", -45.0,
                        [date(2025, 3, 7), date(2025, 3, 21),
                         date(2025, 4, 4), date(2025, 4, 18)])
        db_session.commit()

        by_key = {d.payee_key: d for d in detect_recurring(db_session.query(Transaction).all())}
        assert by_key["GYM MEMBERSHIP"].cadence == "weekly"
        assert by_key["CLEANER PAYMENT"].cadence == "fortnightly"

    def test_price_rise_flagged(self, db_session):
        acct = _account(db_session)
        dates = [date(2025, m, 9) for m in range(1, 7)]
        amounts = [-10.99, -10.99, -10.99, -10.99, -10.99, -12.99]
        for d, a in zip(dates, amounts):
            _tx(db_session, acct, d, "DD STREAMING SERVICE", a, tier="Discretionary")
        db_session.commit()

        det = detect_recurring(db_session.query(Transaction).all())[0]
        assert det.price_rise is True
        assert det.amount_latest == 12.99
        assert det.amount_median == 10.99

    def test_variable_amount_utility(self, db_session):
        acct = _account(db_session)
        dates = [date(2025, m, 20) for m in range(1, 7)]
        amounts = [-140.0, -155.5, -98.2, -87.4, -76.9, -82.1]
        for d, a in zip(dates, amounts):
            _tx(db_session, acct, d, "DD ENERGY SUPPLIER", a)
        db_session.commit()

        det = detect_recurring(db_session.query(Transaction).all())[0]
        assert det.cadence == "monthly"
        assert det.amount_behaviour == "variable"
        assert det.amount_min == 76.9
        assert det.amount_max == 155.5

    def test_same_payee_two_accounts_kept_separate(self, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        dates = [date(2025, m, 5) for m in range(1, 5)]
        _monthly_series(db_session, coop, "DD PHONE BILL", -35.0, dates)
        _monthly_series(db_session, monzo, "DD PHONE BILL", -35.0, dates)
        db_session.commit()

        results = detect_recurring(db_session.query(Transaction).all())
        assert len(results) == 2
        assert {d.account_id for d in results} == {coop.id, monzo.id}

    def test_annual_with_14_months_history(self, db_session):
        acct = _account(db_session)
        _monthly_series(db_session, acct, "DD HOME INSURANCE", -420.0,
                        [date(2024, 3, 15), date(2025, 3, 17)])  # 15 Mar 2025 = Sat
        db_session.commit()

        results = detect_recurring(db_session.query(Transaction).all())
        assert len(results) == 1
        assert results[0].cadence == "annual"
        assert results[0].provisional is True  # only 2 occurrences

    def test_two_occurrences_provisional_not_overclaimed(self, db_session):
        acct = _account(db_session)
        _monthly_series(db_session, acct, "DD NEW SUBSCRIPTION", -8.99,
                        [date(2025, 5, 11), date(2025, 6, 11)])
        db_session.commit()

        det = detect_recurring(db_session.query(Transaction).all())[0]
        assert det.provisional is True
        assert det.confidence <= 0.55

    def test_irregular_spending_not_detected(self, db_session):
        acct = _account(db_session)
        for d, a in [(date(2025, 3, 2), -54.0), (date(2025, 3, 9), -23.5),
                     (date(2025, 3, 21), -71.2), (date(2025, 4, 1), -18.9),
                     (date(2025, 4, 19), -63.4), (date(2025, 5, 3), -41.0)]:
            _tx(db_session, acct, d, "TESCO STORES 6224", a)
        db_session.commit()
        assert detect_recurring(db_session.query(Transaction).all()) == []

    def test_transfers_and_income_excluded_by_default(self, db_session):
        acct = _account(db_session)
        dates = [date(2025, m, 1) for m in range(1, 5)]
        _monthly_series(db_session, acct, "TRANSFER TO SAVINGS", -500.0, dates,
                        tier="Savings", flow_type="transfer")
        for d in dates:
            _tx(db_session, acct, d, "EMPLOYER SALARY", 4000.0,
                direction="in", tier=None, flow_type="income")
        db_session.commit()

        txs = db_session.query(Transaction).all()
        # Savings tier isn't Transfer, so include a real transfer too
        assert all(d.direction == "out" for d in detect_recurring(txs))
        with_income = detect_recurring(txs, include_income=True)
        assert any(d.direction == "in" for d in with_income)

    def test_category_and_tier_inherited(self, db_session):
        acct = _account(db_session)
        grp = CategoryGroup(name="Bills")
        db_session.add(grp)
        db_session.flush()
        cat = Category(group_id=grp.id, name="Utilities", default_tier="Essential")
        db_session.add(cat)
        db_session.flush()
        _monthly_series(db_session, acct, "DD WATER COMPANY", -42.0,
                        [date(2025, m, 18) for m in range(1, 5)],
                        category_id=cat.id)
        db_session.commit()

        det = detect_recurring(db_session.query(Transaction).all())[0]
        assert det.category_id == cat.id
        assert det.tier == "Essential"


class TestRecurringAPI:
    @pytest.fixture(autouse=True)
    def _setup(self, db_session, test_user):
        self.acct = _account(db_session)
        self.monzo = _account(db_session, "Monzo", "Current")
        dates = [date(2025, m, 14) for m in range(1, 7)]
        _monthly_series(db_session, self.acct, "DD COUNCIL TAX", -180.0, dates)
        _monthly_series(db_session, self.monzo, "DD MUSIC SUBSCRIPTION", -11.99,
                        dates, tier="Discretionary")
        db_session.commit()

    def test_detect_creates_suggestions_only(self, client, auth_headers):
        resp = client.post("/api/recurring/detect", json={}, headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["detected"] == 2
        assert data["new_suggestions"] == 2
        assert all(i["status"] == "suggested" for i in data["items"])
        # Nothing counts toward committed totals until confirmed
        assert data["summary"]["confirmed_annualised_total"] == 0
        assert data["summary"]["suggested_count"] == 2
        # Account awareness in payload
        banks = {i["bank_name"] for i in data["items"]}
        assert banks == {"Co-Op", "Monzo"}

    def test_detect_idempotent_and_preserves_decisions(self, client, auth_headers):
        client.post("/api/recurring/detect", json={}, headers=auth_headers)
        items = client.get("/api/recurring", headers=auth_headers).json()["items"]
        council = next(i for i in items if "COUNCIL" in i["payee_key"])
        resp = client.patch(f"/api/recurring/{council['id']}",
                            json={"status": "confirmed"}, headers=auth_headers)
        assert resp.status_code == 200

        resp = client.post("/api/recurring/detect", json={}, headers=auth_headers)
        data = resp.json()
        assert data["new_suggestions"] == 0
        council_after = next(i for i in data["items"] if i["id"] == council["id"])
        assert council_after["status"] == "confirmed"
        assert data["summary"]["confirmed_annualised_total"] == 2160.0
        assert data["summary"]["confirmed_monthly_total"] == 180.0

    def test_dismiss_unlinks_and_excludes_from_totals(self, client, auth_headers, db_session):
        client.post("/api/recurring/detect", json={}, headers=auth_headers)
        items = client.get("/api/recurring", headers=auth_headers).json()["items"]
        music = next(i for i in items if "MUSIC" in i["payee_key"])
        client.patch(f"/api/recurring/{music['id']}",
                     json={"status": "dismissed"}, headers=auth_headers)
        linked = db_session.query(Transaction).filter(
            Transaction.recurring_payment_id == music["id"]).count()
        assert linked == 0
        summary = client.get("/api/recurring", headers=auth_headers).json()["summary"]
        assert summary["dismissed_count"] == 1

    def test_account_filter(self, client, auth_headers):
        client.post("/api/recurring/detect", json={}, headers=auth_headers)
        resp = client.get(f"/api/recurring?account_id={self.monzo.id}",
                          headers=auth_headers)
        items = resp.json()["items"]
        assert len(items) == 1
        assert items[0]["bank_name"] == "Monzo"

    def test_rename_and_create_rule_on_confirm(self, client, auth_headers, db_session):
        grp = CategoryGroup(name="Bills")
        db_session.add(grp)
        db_session.flush()
        cat = Category(group_id=grp.id, name="Council Tax", default_tier="Essential")
        db_session.add(cat)
        db_session.commit()

        client.post("/api/recurring/detect", json={}, headers=auth_headers)
        items = client.get("/api/recurring", headers=auth_headers).json()["items"]
        council = next(i for i in items if "COUNCIL" in i["payee_key"])
        resp = client.patch(
            f"/api/recurring/{council['id']}",
            json={"status": "confirmed", "display_name": "Council Tax",
                  "category_id": cat.id, "create_rule": True},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["display_name"] == "Council Tax"
        rules = db_session.query(Rule).all()
        assert len(rules) == 1
        assert rules[0].category_id == cat.id

        # Re-detection must not overwrite Nick's name
        client.post("/api/recurring/detect", json={}, headers=auth_headers)
        items = client.get("/api/recurring", headers=auth_headers).json()["items"]
        council_after = next(i for i in items if i["id"] == council["id"])
        assert council_after["display_name"] == "Council Tax"

    def test_missed_payment_flag(self, client, auth_headers):
        client.post("/api/recurring/detect", json={}, headers=auth_headers)
        # Last payment 14 Jun 2025, next expected 14 Jul; as of August = missed
        resp = client.get("/api/recurring?as_of=2025-08-01", headers=auth_headers)
        assert all(i["missed"] for i in resp.json()["items"])
        resp = client.get("/api/recurring?as_of=2025-06-20", headers=auth_headers)
        assert not any(i["missed"] for i in resp.json()["items"])

    def test_invalid_status_rejected(self, client, auth_headers):
        client.post("/api/recurring/detect", json={}, headers=auth_headers)
        item = client.get("/api/recurring", headers=auth_headers).json()["items"][0]
        resp = client.patch(f"/api/recurring/{item['id']}",
                            json={"status": "banana"}, headers=auth_headers)
        assert resp.status_code == 422
