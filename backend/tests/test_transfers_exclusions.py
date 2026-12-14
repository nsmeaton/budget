"""Internal transfers count as null; excluded transactions leave reports.

All synthetic data. Covers pairing (same-day/next-day), one-sided
detection, false-positive guards, manual override persistence, and
exclusion respected by dashboard/trends/categories/recurring.
"""
from datetime import date

from budget.backend.models import Account, Category, CategoryGroup, Transaction


def _account(db, bank, name):
    acct = Account(bank_name=bank, account_name=name)
    db.add(acct)
    db.flush()
    return acct


def _category(db, name="Hi-Fi", tier="Discretionary"):
    grp = CategoryGroup(name=f"G-{name}")
    db.add(grp)
    db.flush()
    cat = Category(group_id=grp.id, name=name, default_tier=tier)
    db.add(cat)
    db.flush()
    return cat


def _tx(db, acct, dt, desc, amount, direction=None, flow_type=None,
        tier=None, category_id=None, **kw):
    direction = direction or ("in" if amount > 0 else "out")
    flow_type = flow_type or ("income" if direction == "in" else "spending")
    tx = Transaction(
        account_id=acct.id, date=dt, description=desc, amount=amount,
        direction=direction, flow_type=flow_type, tier=tier,
        category_id=category_id, **kw,
    )
    db.add(tx)
    db.flush()
    return tx


def _detect(client, headers, window=3):
    resp = client.post("/api/transfers/detect",
                       json={"window_days": window}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestTransferPairing:
    def test_same_day_pair_coop_to_monzo(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        out = _tx(db_session, coop, date(2026, 12, 1), "TRANSFER TO MONZO", -200)
        inn = _tx(db_session, monzo, date(2026, 12, 1), "NICK SMEATON", 200)
        db_session.commit()

        data = _detect(client, auth_headers)
        assert data["pairs_detected"] == 1
        db_session.refresh(out); db_session.refresh(inn)
        assert out.internal_transfer and inn.internal_transfer
        assert out.transfer_counterpart_id == inn.id
        assert inn.transfer_counterpart_id == out.id
        assert out.transfer_source == "auto_pair"

    def test_next_day_pair_savings(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        savings = _account(db_session, "Co-Op", "Savings")
        out = _tx(db_session, coop, date(2026, 12, 1),
                  "TRANSFER TO SAVINGS", -500, tier="Savings")
        inn = _tx(db_session, savings, date(2026, 12, 2),
                  "TRANSFER FROM CO-OP MAIN", 500, tier="Savings")
        db_session.commit()

        data = _detect(client, auth_headers)
        assert data["pairs_detected"] == 1
        db_session.refresh(out); db_session.refresh(inn)
        assert out.internal_transfer and inn.internal_transfer

    def test_outside_window_not_paired_but_one_sided(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        out = _tx(db_session, coop, date(2026, 12, 1), "TRANSFER TO MONZO", -200)
        inn = _tx(db_session, monzo, date(2026, 12, 10), "NICK SMEATON", 200)
        db_session.commit()

        data = _detect(client, auth_headers, window=3)
        assert data["pairs_detected"] == 0
        db_session.refresh(out); db_session.refresh(inn)
        # Strong one-sided signal on the out leg still marks it null;
        # own-name alone on the in leg does not.
        assert out.internal_transfer
        assert out.transfer_source == "auto_one_sided"
        assert not inn.internal_transfer

    def test_equal_amount_coincidence_not_paired(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        out = _tx(db_session, coop, date(2026, 12, 1), "TESCO STORES", -50)
        inn = _tx(db_session, monzo, date(2026, 12, 1), "REFUND AMAZON", 50)
        db_session.commit()

        data = _detect(client, auth_headers)
        assert data["pairs_detected"] == 0
        assert data["one_sided_detected"] == 0
        db_session.refresh(out); db_session.refresh(inn)
        assert not out.internal_transfer and not inn.internal_transfer

    def test_transfer_to_someone_else_not_paired(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        out = _tx(db_session, coop, date(2026, 12, 1),
                  "FASTER PAYMENT TO JOHN SMITH", -50)
        inn = _tx(db_session, monzo, date(2026, 12, 1), "BIRTHDAY MONEY", 50)
        db_session.commit()

        data = _detect(client, auth_headers)
        assert data["pairs_detected"] == 0
        db_session.refresh(out); db_session.refresh(inn)
        assert not out.internal_transfer and not inn.internal_transfer

    def test_one_to_one_nearest_wins(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        out1 = _tx(db_session, coop, date(2026, 12, 1), "TRANSFER TO MONZO", -100)
        out2 = _tx(db_session, coop, date(2026, 12, 3), "TRANSFER TO MONZO", -100)
        inn = _tx(db_session, monzo, date(2026, 12, 3), "NICK SMEATON", 100)
        db_session.commit()

        _detect(client, auth_headers)
        db_session.refresh(out1); db_session.refresh(out2); db_session.refresh(inn)
        # The 3 Dec out leg pairs with the 3 Dec in leg; the 1 Dec leg is
        # left one-sided (still null, but not linked to the same in leg).
        assert out2.transfer_counterpart_id == inn.id
        assert out1.transfer_counterpart_id is None
        assert out1.internal_transfer  # one-sided

    def test_amount_mismatch_not_paired(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        _tx(db_session, coop, date(2026, 12, 1), "TRANSFER TO MONZO", -200)
        inn = _tx(db_session, monzo, date(2026, 12, 1), "NICK SMEATON", 199.50)
        db_session.commit()

        data = _detect(client, auth_headers)
        assert data["pairs_detected"] == 0
        db_session.refresh(inn)
        assert not inn.internal_transfer


class TestOneSided:
    def test_counterpart_not_imported(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        out = _tx(db_session, coop, date(2026, 12, 1), "TRANSFER TO MONZO", -300)
        salary = _tx(db_session, coop, date(2026, 12, 1),
                     "FPI EMPLOYER LTD SALARY", 5000, income_type="salary")
        db_session.commit()

        data = _detect(client, auth_headers)
        assert data["one_sided_detected"] == 1
        db_session.refresh(out); db_session.refresh(salary)
        assert out.internal_transfer
        assert not salary.internal_transfer

    def test_existing_transfer_classification(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        out = _tx(db_session, coop, date(2026, 12, 1), "TO MONZO", -200,
                  flow_type="transfer", tier="Transfer")
        db_session.commit()
        _detect(client, auth_headers)
        db_session.refresh(out)
        assert out.internal_transfer


class TestManualOverride:
    def test_unmark_persists_across_redetect(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        out = _tx(db_session, coop, date(2026, 12, 1), "TRANSFER TO MONZO", -200)
        inn = _tx(db_session, monzo, date(2026, 12, 1), "NICK SMEATON", 200)
        db_session.commit()
        _detect(client, auth_headers)

        resp = client.post(f"/api/transfers/{out.id}/unmark", headers=auth_headers)
        assert resp.status_code == 200
        db_session.refresh(out); db_session.refresh(inn)
        assert not out.internal_transfer and not inn.internal_transfer
        assert out.transfer_override == "not_internal"
        assert inn.transfer_override == "not_internal"

        _detect(client, auth_headers)
        db_session.refresh(out); db_session.refresh(inn)
        assert not out.internal_transfer and not inn.internal_transfer

    def test_manual_mark_persists(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        out = _tx(db_session, coop, date(2026, 12, 1), "MYSTERY PAYMENT", -75)
        db_session.commit()

        resp = client.post(f"/api/transfers/{out.id}/mark",
                           json={}, headers=auth_headers)
        assert resp.status_code == 200
        _detect(client, auth_headers)
        db_session.refresh(out)
        assert out.internal_transfer
        assert out.transfer_source == "manual"

    def test_review_list(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        _tx(db_session, coop, date(2026, 12, 1), "TRANSFER TO MONZO", -200)
        _tx(db_session, monzo, date(2026, 12, 1), "NICK SMEATON", 200)
        _tx(db_session, coop, date(2026, 12, 2), "TRANSFER TO SAVINGS", -500)
        db_session.commit()
        _detect(client, auth_headers)

        resp = client.get("/api/transfers", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["summary"]["pair_count"] == 1
        assert data["summary"]["one_sided_count"] == 1
        assert data["summary"]["total_marked"] == 3
        pair = [i for i in data["items"]
                if i["out_transaction"] and i["in_transaction"]][0]
        assert pair["amount"] == 200
        assert pair["out_transaction"]["bank_name"] == "Co-Op"
        assert pair["in_transaction"]["bank_name"] == "Monzo"


class TestReportsIgnoreInternalAndExcluded:
    def _setup(self, db):
        coop = _account(db, "Co-Op", "Main")
        monzo = _account(db, "Monzo", "Current")
        cat = _category(db)
        _tx(db, coop, date(2026, 12, 1), "EMPLOYER SALARY", 5000,
            income_type="salary")
        _tx(db, coop, date(2026, 12, 5), "TESCO", -100, tier="Essential")
        big = _tx(db, coop, date(2026, 12, 6), "SPEAKER SHOP", -12000,
                  tier="Discretionary", category_id=cat.id)
        _tx(db, coop, date(2026, 12, 7), "TRANSFER TO MONZO", -1000)
        _tx(db, monzo, date(2026, 12, 7), "NICK SMEATON", 1000)
        db.commit()
        return coop, monzo, cat, big

    def test_dashboard(self, client, auth_headers, db_session):
        _, _, _, big = self._setup(db_session)
        _detect(client, auth_headers)
        resp = client.post("/api/transactions/bulk-flags",
                           json={"transaction_ids": [big.id],
                                 "excluded_from_reports": True},
                           headers=auth_headers)
        assert resp.status_code == 200

        data = client.get(
            "/api/dashboard?date_from=2026-12-01&date_to=2026-12-31",
            headers=auth_headers).json()
        assert data["kpis"]["total_income"] == 5000  # Monzo leg not income
        assert data["kpis"]["total_spending"] == 100  # speakers excluded
        assert data["excluded_count"] == 1
        assert data["internal_transfer_count"] == 2
        dec = data["monthly_breakdown"][0]
        assert dec["transfers"] == 0
        assert dec["net"] == 4900

    def test_trends(self, client, auth_headers, db_session):
        _, _, cat, big = self._setup(db_session)
        _detect(client, auth_headers)
        client.post("/api/transactions/bulk-flags",
                    json={"transaction_ids": [big.id],
                          "excluded_from_reports": True},
                    headers=auth_headers)

        data = client.get(
            "/api/trends?date_from=2026-12-01&date_to=2026-12-31",
            headers=auth_headers).json()
        assert data["excluded_count"] == 1
        assert data["internal_transfer_count"] == 2
        names = {c["category_name"]: c for c in data["category_trends"]}
        assert "Hi-Fi" not in names  # only tx excluded
        ivs = data["income_vs_spending"][0]
        assert ivs["income"] == 5000
        assert ivs["spending"] == 100

    def test_category_totals(self, client, auth_headers, db_session):
        _, _, cat, big = self._setup(db_session)
        client.post("/api/transactions/bulk-flags",
                    json={"transaction_ids": [big.id],
                          "excluded_from_reports": True},
                    headers=auth_headers)
        cats = client.get("/api/categories", headers=auth_headers).json()
        hifi = [c for c in cats if c["name"] == "Hi-Fi"][0]
        assert hifi["total_spend"] == 0
        assert hifi["transaction_count"] == 0

    def test_excluded_still_listed_with_filter(self, client, auth_headers, db_session):
        _, _, _, big = self._setup(db_session)
        client.put(f"/api/transactions/{big.id}",
                   json={"excluded_from_reports": True}, headers=auth_headers)

        all_items = client.get(
            "/api/transactions?date_from=2026-12-01&date_to=2026-12-31",
            headers=auth_headers).json()["items"]
        big_row = [t for t in all_items if t["id"] == big.id][0]
        assert big_row["excluded_from_reports"] is True

        excluded = client.get(
            "/api/transactions?report_status=excluded",
            headers=auth_headers).json()["items"]
        assert [t["id"] for t in excluded] == [big.id]

        reportable = client.get(
            "/api/transactions?report_status=reportable&date_from=2026-12-01&date_to=2026-12-31",
            headers=auth_headers).json()["items"]
        assert big.id not in [t["id"] for t in reportable]

    def test_exclude_matching_payee(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        a = _tx(db_session, coop, date(2026, 11, 6), "SPEAKER SHOP 1234", -100)
        b = _tx(db_session, coop, date(2026, 12, 6), "SPEAKER SHOP 9876", -12000)
        c = _tx(db_session, coop, date(2026, 12, 6), "TESCO", -50)
        db_session.commit()

        resp = client.post("/api/transactions/exclude-matching",
                           json={"transaction_id": b.id, "excluded": True},
                           headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["updated"] == 2
        for tx, expected in ((a, True), (b, True), (c, False)):
            db_session.refresh(tx)
            assert tx.excluded_from_reports is expected

    def test_recurring_ignores_excluded_and_internal(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        monzo = _account(db_session, "Monzo", "Current")
        # Monthly internal move — must not become a recurring suggestion
        for month in (10, 11, 12):
            _tx(db_session, coop, date(2026, month, 1), "TRANSFER TO MONZO", -200)
            _tx(db_session, monzo, date(2026, month, 1), "NICK SMEATON", 200)
        # Monthly subscription, all occurrences excluded
        subs = [
            _tx(db_session, coop, date(2026, month, 15), "NETFLIX.COM", -12.99,
                excluded_from_reports=True)
            for month in (10, 11, 12)
        ]
        db_session.commit()
        _detect(client, auth_headers)

        resp = client.post("/api/recurring/detect", json={},
                           headers=auth_headers)
        assert resp.status_code == 200
        names = [i["display_name"] for i in resp.json()["items"]]
        assert not any("Monzo" in n or "Netflix" in n for n in names)

    def test_confirmed_recurring_all_excluded_zeroed(self, client, auth_headers, db_session):
        coop = _account(db_session, "Co-Op", "Main")
        subs = [
            _tx(db_session, coop, date(2026, month, 15), "NETFLIX.COM", -12.99)
            for month in (10, 11, 12)
        ]
        db_session.commit()
        detected = client.post("/api/recurring/detect", json={},
                               headers=auth_headers).json()
        rp = detected["items"][0]
        client.patch(f"/api/recurring/{rp['id']}",
                     json={"status": "confirmed"}, headers=auth_headers)

        client.post("/api/transactions/bulk-flags",
                    json={"transaction_ids": [t.id for t in subs],
                          "excluded_from_reports": True},
                    headers=auth_headers)
        again = client.post("/api/recurring/detect", json={},
                            headers=auth_headers).json()
        row = [i for i in again["items"] if i["id"] == rp["id"]][0]
        assert row["status"] == "confirmed"  # Nick's decision kept
        assert row["occurrence_count"] == 0
        assert row["annualised_cost"] == 0
        assert again["summary"]["confirmed_annualised_total"] == 0
