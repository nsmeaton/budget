"""Classification intelligence tests — fuzzy payees, merchant KB, feedback
learning. Synthetic data only."""
import json
from datetime import date

import pytest

from budget.backend.merchants import load_merchants, match_merchant
from budget.backend.models import (
    Account, Category, CategoryGroup, RecurringPayment, Transaction,
)
from budget.backend.recurring import detect_recurring, same_payee
from budget.backend.tests.test_recurring import _account, _monthly_series, _tx


class TestFuzzyPayee:
    def test_variants_collapse(self):
        assert same_payee("NETFLIX COM", "NETFLIX INTERNATIONAL")
        assert same_payee("NETFLIX", "NETFLIX COM")
        assert same_payee("SKY DIGITAL", "SKY")
        assert same_payee("OCTOPUS ENERGY LTD", "OCTOPUS ENERGY")

    def test_distinct_payees_not_merged(self):
        # Subset / shared first token alone must not over-merge.
        assert not same_payee("SKY", "SKY MOBILE")
        assert not same_payee("AMAZON PRIME", "AMAZON MUSIC")
        assert not same_payee("VIRGIN MEDIA", "VIRGIN MOBILE")
        assert not same_payee("BRITISH GAS", "BRITISH TELECOM")
        assert not same_payee("OCTOPUS ENERGY", "OCTOPUS INVESTMENTS")
        assert not same_payee("TESCO", "TESCO MOBILE")

    def test_variant_descriptions_one_detection(self, db_session):
        acct = _account(db_session)
        descs = ["DD NETFLIX.COM 111111", "NETFLIX INTERNATIONAL",
                 "DD NETFLIX.COM 222222", "NETFLIX 866579"]
        for m, desc in zip(range(1, 5), descs):
            _tx(db_session, acct, date(2025, m, 9), desc, -12.99,
                tier="Discretionary")
        db_session.commit()

        results = detect_recurring(db_session.query(Transaction).all())
        assert len(results) == 1
        det = results[0]
        assert det.occurrence_count == 4
        assert det.merchant_name == "Netflix"
        assert det.display_name == "Netflix"
        assert "NETFLIX COM" in det.aliases
        assert "NETFLIX INTERNATIONAL" in det.aliases

    def test_distinct_subscriptions_stay_separate(self, db_session):
        acct = _account(db_session)
        dates = [date(2025, m, 5) for m in range(1, 5)]
        _monthly_series(db_session, acct, "DD VIRGIN MEDIA", -45.0, dates)
        _monthly_series(db_session, acct, "DD VIRGIN MOBILE", -15.0, dates)
        db_session.commit()
        results = detect_recurring(db_session.query(Transaction).all())
        assert len(results) == 2


class TestMerchantKnowledgeBase:
    def test_kb_loads_and_is_substantial(self):
        merchants = load_merchants()
        assert len(merchants) >= 80
        sectors = {m.sector for m in merchants}
        assert {"energy", "water", "broadband", "mobile", "insurance",
                "streaming", "gym", "charity", "council_tax"} <= sectors

    def test_specific_pattern_wins(self):
        assert match_merchant("SKY MOBILE").merchant.name == "Sky Mobile"
        assert match_merchant("AMAZON MUSIC").merchant.name == "Amazon Music"
        assert match_merchant("AMAZON PRIME").merchant.name == "Amazon Prime"

    def test_generic_council_tax_pattern(self):
        match = match_merchant("MILTON KEYNES COUNCIL")
        assert match.merchant.name == "Council Tax"
        assert match.merchant.category == "Council Tax"

    def test_unknown_payee_no_match(self):
        assert match_merchant("SOME LOCAL SHOP XYZ") is None

    def test_detection_labels_and_classifies(self, db_session):
        acct = _account(db_session)
        _monthly_series(db_session, acct, "DD OCTOPUS ENERGY 998877", -120.0,
                        [date(2025, m, 20) for m in range(1, 5)])
        db_session.commit()
        det = detect_recurring(db_session.query(Transaction).all())[0]
        assert det.merchant_name == "Octopus Energy"
        assert det.display_name == "Octopus Energy"
        assert det.suggested_category == "Gas / Electric"
        assert det.sector == "energy"
        assert det.payment_type == "direct_debit"

    def test_known_merchant_boosts_confidence(self, db_session):
        acct = _account(db_session)
        dates = [date(2025, m, 9) for m in range(1, 4)]
        _monthly_series(db_session, acct, "DD NETFLIX", -12.99, dates,
                        tier="Discretionary")
        _monthly_series(db_session, acct, "DD UNKNOWN STREAMER", -12.99, dates,
                        tier="Discretionary")
        db_session.commit()
        by_key = {d.payee_key: d
                  for d in detect_recurring(db_session.query(Transaction).all())}
        assert by_key["NETFLIX"].confidence > by_key["UNKNOWN STREAMER"].confidence


class TestFeedbackLearning:
    @pytest.fixture(autouse=True)
    def _setup(self, db_session, test_user):
        self.acct = _account(db_session)
        self.dates = [date(2025, m, 9) for m in range(1, 5)]
        _monthly_series(db_session, self.acct, "DD NETFLIX.COM 111111",
                        -12.99, self.dates, tier="Discretionary")
        db_session.commit()

    def _detect(self, client, auth_headers):
        resp = client.post("/api/recurring/detect", json={}, headers=auth_headers)
        assert resp.status_code == 200
        return resp.json()

    def test_dismissed_variant_does_not_resurface(
            self, client, auth_headers, db_session):
        data = self._detect(client, auth_headers)
        assert data["new_suggestions"] == 1
        item = data["items"][0]
        client.patch(f"/api/recurring/{item['id']}",
                     json={"status": "dismissed"}, headers=auth_headers)

        # New occurrence arrives under a variant description.
        _tx(db_session, self.acct, date(2025, 5, 9),
            "NETFLIX INTERNATIONAL", -12.99, tier="Discretionary")
        db_session.commit()

        data = self._detect(client, auth_headers)
        assert data["new_suggestions"] == 0
        assert len(data["items"]) == 1
        assert data["items"][0]["status"] == "dismissed"
        assert "NETFLIX INTERNATIONAL" in data["items"][0]["aliases"]
        # Dismissed occurrences stay unlinked.
        linked = db_session.query(Transaction).filter(
            Transaction.recurring_payment_id == item["id"]).count()
        assert linked == 0

    def test_confirmed_variant_auto_links_and_category_propagates(
            self, client, auth_headers, db_session):
        grp = CategoryGroup(name="Subscriptions")
        db_session.add(grp)
        db_session.flush()
        cat = Category(group_id=grp.id, name="Netflix",
                       default_tier="Discretionary")
        db_session.add(cat)
        db_session.commit()

        data = self._detect(client, auth_headers)
        item = data["items"][0]
        client.patch(f"/api/recurring/{item['id']}",
                     json={"status": "confirmed", "category_id": cat.id,
                           "display_name": "Netflix (family)"},
                     headers=auth_headers)

        # New occurrence, variant description, uncategorised.
        new_tx = _tx(db_session, self.acct, date(2025, 5, 9),
                     "NETFLIX INTERNATIONAL", -12.99, tier=None)
        db_session.commit()

        data = self._detect(client, auth_headers)
        assert data["new_suggestions"] == 0
        after = data["items"][0]
        assert after["status"] == "confirmed"
        assert after["display_name"] == "Netflix (family)"  # rename learned
        assert after["category_id"] == cat.id
        db_session.refresh(new_tx)
        assert new_tx.recurring_payment_id == item["id"]  # auto-linked
        assert new_tx.category_id == cat.id  # category propagated

    def test_category_propagates_on_patch_to_uncategorised_only(
            self, client, auth_headers, db_session):
        grp = CategoryGroup(name="Subscriptions")
        db_session.add(grp)
        db_session.flush()
        cat = Category(group_id=grp.id, name="Streaming",
                       default_tier="Discretionary")
        other = Category(group_id=grp.id, name="Other Cat")
        db_session.add_all([cat, other])
        db_session.commit()
        # One occurrence already categorised differently by Nick.
        txs = db_session.query(Transaction).all()
        txs[0].category_id = other.id
        db_session.commit()

        data = self._detect(client, auth_headers)
        item = data["items"][0]
        client.patch(f"/api/recurring/{item['id']}",
                     json={"status": "confirmed", "category_id": cat.id},
                     headers=auth_headers)
        db_session.expire_all()
        cats = [t.category_id for t in
                db_session.query(Transaction).order_by(Transaction.id)]
        assert cats[0] == other.id  # never overwritten
        assert cats[1:] == [cat.id] * 3

    def test_reset_learned_forgets_decision(
            self, client, auth_headers, db_session):
        data = self._detect(client, auth_headers)
        item = data["items"][0]
        client.patch(f"/api/recurring/{item['id']}",
                     json={"status": "dismissed"}, headers=auth_headers)
        _tx(db_session, self.acct, date(2025, 5, 9),
            "NETFLIX INTERNATIONAL", -12.99, tier="Discretionary")
        db_session.commit()
        self._detect(client, auth_headers)  # learns the alias

        resp = client.patch(f"/api/recurring/{item['id']}",
                            json={"reset_learned": True}, headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["status"] == "suggested"
        assert resp.json()["aliases"] == []
        assert resp.json()["user_edited"] is False

    def test_preexisting_variant_rows_merge(
            self, client, auth_headers, db_session):
        # Simulate rows created before fuzzy matching existed.
        dismissed = RecurringPayment(
            payee_key="NETFLIX COM", display_name="Netflix Com",
            account_id=self.acct.id, direction="out", cadence="monthly",
            status="dismissed", aliases=json.dumps([]),
        )
        suggested = RecurringPayment(
            payee_key="NETFLIX INTERNATIONAL", display_name="Netflix Intl",
            account_id=self.acct.id, direction="out", cadence="monthly",
            status="suggested", aliases=json.dumps([]),
        )
        db_session.add_all([dismissed, suggested])
        db_session.commit()

        data = self._detect(client, auth_headers)
        assert data["new_suggestions"] == 0
        assert len(data["items"]) == 1
        assert data["items"][0]["status"] == "dismissed"  # decision wins
        assert db_session.query(RecurringPayment).count() == 1

    def test_suggested_category_adopted_when_category_exists(
            self, client, auth_headers, db_session):
        grp = CategoryGroup(name="Subscriptions")
        db_session.add(grp)
        db_session.flush()
        cat = Category(group_id=grp.id, name="Netflix",
                       default_tier="Discretionary")
        db_session.add(cat)
        db_session.commit()

        data = self._detect(client, auth_headers)
        item = data["items"][0]
        assert item["merchant_name"] == "Netflix"
        assert item["suggested_category"] == "Netflix"
        assert item["category_id"] == cat.id
