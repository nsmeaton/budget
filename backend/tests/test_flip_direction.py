"""Flip in/out for existing transactions (post-import direction fix)."""
from datetime import date

import pytest

from budget.backend.models import Account, RecurringPayment, Transaction


def _account(db, bank="Co-op", name="Main"):
    acct = Account(bank_name=bank, account_name=name)
    db.add(acct)
    db.commit()
    db.refresh(acct)
    return acct


def _tx(db, acct, amount, description="ACME PAYROLL", day=28, **kw):
    tx = Transaction(
        account_id=acct.id,
        date=date(2026, 4, day),
        description=description,
        amount=amount,
        direction="in" if amount > 0 else "out",
        flow_type=kw.pop("flow_type", "income" if amount > 0 else "spending"),
        **kw,
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return tx


def _flip(client, headers, ids):
    return client.post("/api/transactions/flip-direction",
                       json={"transaction_ids": ids}, headers=headers)


class TestFlipDirection:
    def test_requires_auth(self, client, db_session):
        acct = _account(db_session)
        tx = _tx(db_session, acct, -3000.0)
        resp = client.post("/api/transactions/flip-direction",
                           json={"transaction_ids": [tx.id]})
        assert resp.status_code in (401, 403)
        db_session.refresh(tx)
        assert tx.amount == -3000.0

    def test_single_flip_salary_out_to_in(self, client, auth_headers, db_session):
        acct = _account(db_session)
        tx = _tx(db_session, acct, -3000.0)  # salary mis-parsed as out
        resp = _flip(client, auth_headers, [tx.id])
        assert resp.status_code == 200
        assert resp.json()["flipped"] == 1
        db_session.refresh(tx)
        assert tx.amount == 3000.0
        assert tx.direction == "in"
        assert tx.flow_type == "income"

    def test_flip_in_to_out_clears_income_type(self, client, auth_headers, db_session):
        acct = _account(db_session)
        tx = _tx(db_session, acct, 3000.0, income_type="salary")
        resp = _flip(client, auth_headers, [tx.id])
        assert resp.status_code == 200
        db_session.refresh(tx)
        assert tx.amount == -3000.0
        assert tx.direction == "out"
        assert tx.flow_type == "spending"
        assert tx.income_type is None

    def test_bulk_flip_monthly_rows(self, client, auth_headers, db_session):
        acct = _account(db_session)
        txs = [_tx(db_session, acct, -3000.0, day=d) for d in (5, 12, 19, 26)]
        other = _tx(db_session, acct, -50.0, description="TESCO", day=6)
        resp = _flip(client, auth_headers, [t.id for t in txs])
        assert resp.status_code == 200
        assert resp.json()["flipped"] == 4
        for tx in txs:
            db_session.refresh(tx)
            assert tx.amount == 3000.0 and tx.direction == "in"
        db_session.refresh(other)
        assert other.amount == -50.0

    def test_empty_and_unknown_ids(self, client, auth_headers):
        assert _flip(client, auth_headers, []).status_code == 400
        assert _flip(client, auth_headers, [99999]).status_code == 404

    def test_split_family_flips_as_unit_from_child(
            self, client, auth_headers, db_session):
        acct = _account(db_session)
        parent = _tx(db_session, acct, -100.0, description="BIG SHOP")
        resp = client.post(f"/api/transactions/{parent.id}/split", json={
            "children": [{"amount": 60.0}, {"amount": 40.0}],
        }, headers=auth_headers)
        assert resp.status_code == 200
        children = db_session.query(Transaction).filter(
            Transaction.parent_id == parent.id).all()
        assert len(children) == 2

        # Selecting one child flips parent + all siblings.
        resp = _flip(client, auth_headers, [children[0].id])
        assert resp.status_code == 200
        assert resp.json()["flipped"] == 3
        db_session.refresh(parent)
        assert parent.amount == 100.0 and parent.direction == "in"
        for child in children:
            db_session.refresh(child)
            assert child.amount > 0 and child.direction == "in"
        assert sum(c.amount for c in children) == pytest.approx(parent.amount)

    def test_transfer_pair_broken_and_counterpart_cleared(
            self, client, auth_headers, db_session):
        main = _account(db_session, "Co-op", "Main")
        monzo = _account(db_session, "Monzo", "Monzo")
        out_leg = _tx(db_session, main, -500.0,
                      description="TRANSFER TO MONZO", day=10,
                      flow_type="transfer")
        in_leg = _tx(db_session, monzo, 500.0,
                     description="TRANSFER FROM CO-OP", day=10,
                     flow_type="transfer")
        for leg, partner in ((out_leg, in_leg), (in_leg, out_leg)):
            leg.internal_transfer = True
            leg.transfer_source = "manual"
            leg.transfer_override = "internal"
            leg.transfer_counterpart_id = partner.id
        db_session.commit()

        # Flip only the out leg: pair no longer balances, both unmarked.
        resp = _flip(client, auth_headers, [out_leg.id])
        assert resp.status_code == 200
        db_session.refresh(out_leg)
        db_session.refresh(in_leg)
        assert out_leg.amount == 500.0 and out_leg.direction == "in"
        assert out_leg.flow_type == "transfer"  # untouched
        # Pair broken; re-detection may re-mark the flipped leg
        # one-sided (description still names Monzo), but never paired.
        assert out_leg.transfer_counterpart_id is None
        assert out_leg.transfer_source in (None, "auto_one_sided")
        # Counterpart un-paired too (may be re-marked one-sided by
        # re-detection, but its manual override/pairing is gone).
        assert in_leg.transfer_counterpart_id is None
        assert in_leg.transfer_override is None
        assert in_leg.transfer_source in (None, "auto_one_sided")
        assert in_leg.amount == 500.0  # counterpart itself not flipped

    def test_flipping_both_legs_repairs_pair(
            self, client, auth_headers, db_session):
        main = _account(db_session, "Co-op", "Main")
        monzo = _account(db_session, "Monzo", "Monzo")
        # Both legs imported backwards.
        leg_a = _tx(db_session, main, 500.0,
                    description="TRANSFER TO MONZO", day=10,
                    flow_type="transfer")
        leg_b = _tx(db_session, monzo, -500.0,
                    description="TRANSFER FROM CO-OP", day=10,
                    flow_type="transfer")
        resp = _flip(client, auth_headers, [leg_a.id, leg_b.id])
        assert resp.status_code == 200
        db_session.refresh(leg_a)
        db_session.refresh(leg_b)
        assert leg_a.amount == -500.0 and leg_b.amount == 500.0
        # Re-detection pairs them again as an internal transfer.
        assert leg_a.internal_transfer and leg_b.internal_transfer
        assert leg_a.transfer_counterpart_id == leg_b.id

    def test_recurring_link_dropped(self, client, auth_headers, db_session):
        acct = _account(db_session)
        rp = RecurringPayment(
            payee_key="acme payroll", display_name="ACME PAYROLL",
            account_id=acct.id, direction="out", cadence="monthly",
            status="confirmed",
        )
        db_session.add(rp)
        db_session.commit()
        tx = _tx(db_session, acct, -3000.0, recurring_payment_id=rp.id)
        resp = _flip(client, auth_headers, [tx.id])
        assert resp.status_code == 200
        assert resp.json()["recurring_unlinked"] == 1
        db_session.refresh(tx)
        assert tx.recurring_payment_id is None
        assert tx.amount == 3000.0
