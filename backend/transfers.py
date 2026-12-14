"""Internal-transfer detection + report-exclusion helpers.

Nick moves money between his own accounts a lot (Co-op main <-> Monzo,
Co-op <-> Co-op Savings...). Those movements must count as null in every
report: not income, not spending, not savings.

Detection, in order:
1. Matched pairs — money out of one of his accounts and into another,
   exact same amount (to the penny; no tolerance, deliberately — a fee or
   partial move is Nick's call to mark manually), within a configurable
   window (default 3 days, incoming leg may post a day before the
   outgoing leg). A pair needs a description/classification signal on at
   least one side, so equal-amount coincidences (two unrelated £50s)
   don't pair up. Matching is one-to-one, best score / nearest date wins.
2. One-sided — the counterpart account may not be imported. A strong
   signal alone marks it: existing tier/flow_type "Transfer"
   classification, or a description naming his own name, savings, or
   another of his accounts alongside a transfer marker.

Nick's manual decisions (transfer_override) always win and persist across
re-detection, mirroring the recurring-payments feedback learning.
Re-running detection clears previous *auto* marks and re-decides; manual
marks are untouched.

Excluded-from-reports is the sibling concept: a per-transaction flag for
rare very large purchases that would skew monthly results. The row stays
in the DB and in Transactions; every report skips it.
"""
from __future__ import annotations

import re
from collections import defaultdict

from .models import Account, Transaction

# Nick's surname — "NICK SMEATON" / "MR N SMEATON" in a description is a
# strong own-account signal. This is a single-user personal app.
OWN_NAME_TOKENS = {"SMEATON"}

_TRANSFER_MARKERS = re.compile(
    r"\b(TRANSFER|TFR|FASTER PAYMENT|FPI|FPO|INTERNAL|OWN ACCOUNT|"
    r"BETWEEN ACCOUNTS|SWEEP|TOP ?UP)\b"
)
_STRONG_PHRASES = re.compile(
    r"\b(INTERNAL TRANSFER|OWN ACCOUNT|BETWEEN ACCOUNTS|"
    r"(TO|FROM) (MY )?SAVINGS|SAVINGS (TRANSFER|ACCOUNT)|"
    r"(TO|FROM) (MY )?OWN)\b"
)
_GENERIC_ACCOUNT_TOKENS = {"ACCOUNT", "CURRENT", "MAIN", "THE", "MY"}

# Bank names in a description suggest the other leg lives at that bank,
# even if that account hasn't been created/imported in the app yet.
_KNOWN_BANKS = {
    "MONZO", "STARLING", "REVOLUT", "COOP", "BARCLAYS", "HSBC", "LLOYDS",
    "NATWEST", "SANTANDER", "HALIFAX", "NATIONWIDE", "CHASE", "TSB",
    "FIRST DIRECT", "SMILE", "CAHOOT",
}


def is_reportable(tx) -> bool:
    """Counts in reports: not excluded, not an internal transfer."""
    return not getattr(tx, "excluded_from_reports", False) \
        and not getattr(tx, "internal_transfer", False)


def _normalise(text: str) -> str:
    text = re.sub(r"[^A-Z0-9 ]+", " ", (text or "").upper())
    return re.sub(r"\s+", " ", text).strip()


def _account_labels(accounts) -> dict[int, list[str]]:
    """Searchable label phrases per account, e.g. 'MONZO', 'CO OP', 'SAVINGS'."""
    labels: dict[int, list[str]] = {}
    for acct in accounts:
        phrases = []
        for raw in (acct.bank_name, acct.account_name,
                    f"{acct.bank_name} {acct.account_name}"):
            phrase = _normalise(raw)
            tokens = [t for t in phrase.split()
                      if t not in _GENERIC_ACCOUNT_TOKENS]
            if tokens:
                phrases.append(" ".join(tokens))
        # "CO OP" also appears as "COOP"
        phrases += [p.replace(" ", "") for p in list(phrases) if " " in p]
        labels[acct.id] = sorted(set(phrases), key=len, reverse=True)
    return labels


def _mentions_label(desc_norm: str, phrases: list[str]) -> bool:
    padded = f" {desc_norm} "
    squashed = desc_norm.replace(" ", "")
    for phrase in phrases:
        if f" {phrase} " in padded or phrase in squashed:
            return True
    return False


def transfer_signal(tx, labels: dict[int, list[str]]) -> int:
    """0 = none, 1 = weak, 2 = own-name, 3 = strong.

    Strong: existing Transfer classification, an explicit own/savings
    phrase, a transfer marker naming his own name / savings / another of
    his accounts, or another account's label in the description.
    """
    desc = _normalise(tx.description)
    tokens = set(desc.split())
    other_labels = [p for acct_id, phrases in labels.items()
                    if acct_id != tx.account_id for p in phrases]
    mentions_other = _mentions_label(desc, other_labels)
    if not mentions_other:
        own = " ".join(labels.get(tx.account_id, []))
        squashed = desc.replace(" ", "")
        mentions_other = any(
            bank.replace(" ", "") in squashed
            and bank.replace(" ", "") not in own.replace(" ", "")
            for bank in _KNOWN_BANKS
        )
    mentions_savings = "SAVINGS" in tokens
    mentions_own_name = bool(tokens & OWN_NAME_TOKENS)
    has_marker = bool(_TRANSFER_MARKERS.search(desc))

    if tx.tier == "Transfer" or tx.flow_type == "transfer":
        return 3
    if _STRONG_PHRASES.search(desc):
        return 3
    if has_marker and (mentions_other or mentions_savings or mentions_own_name):
        return 3
    if mentions_other:
        # e.g. out of Co-op described simply as "MONZO", or into Monzo
        # described as "CO-OP" — the other account is named.
        return 3
    if mentions_own_name:
        return 2
    if has_marker or mentions_savings or tx.tier == "Savings":
        return 1
    return 0


def _pair_score(out_tx, in_tx, out_signal: int, in_signal: int,
                labels: dict[int, list[str]]) -> float | None:
    """Score a candidate pair, or None if it must not pair."""
    if out_tx.account_id == in_tx.account_id:
        return None
    # Exact amount to the penny — no tolerance (see module docstring).
    if abs(abs(out_tx.amount) - abs(in_tx.amount)) > 0.005:
        return None
    # At least one side must actually look like a transfer. This is the
    # false-positive guard for equal-amount coincidences.
    if out_signal + in_signal < 3:
        return None
    day_gap = (in_tx.date - out_tx.date).days
    score = (out_signal + in_signal) * 10 - abs(day_gap) * 2
    if day_gap < 0:
        score -= 3  # incoming posting first is possible but less likely
    # Cross-mentions: each leg naming the other's account.
    if _mentions_label(_normalise(out_tx.description),
                       labels.get(in_tx.account_id, [])):
        score += 5
    if _mentions_label(_normalise(in_tx.description),
                       labels.get(out_tx.account_id, [])):
        score += 5
    return score


def find_transfer_pairs(transactions, accounts, window_days: int = 3):
    """Greedy one-to-one pairing. Returns [(out_tx, in_tx, score), ...]."""
    labels = _account_labels(accounts)
    outs = [t for t in transactions if t.direction == "out"]
    ins = [t for t in transactions if t.direction == "in"]
    signals = {t.id: transfer_signal(t, labels) for t in transactions}

    candidates = []
    for out_tx in outs:
        for in_tx in ins:
            day_gap = (in_tx.date - out_tx.date).days
            if day_gap < -1 or day_gap > window_days:
                continue
            score = _pair_score(out_tx, in_tx, signals[out_tx.id],
                                signals[in_tx.id], labels)
            if score is not None:
                candidates.append((score, out_tx, in_tx))
    # Best score first; nearest date breaks ties via the score itself.
    candidates.sort(key=lambda c: c[0], reverse=True)

    used: set[int] = set()
    pairs = []
    for score, out_tx, in_tx in candidates:
        if out_tx.id in used or in_tx.id in used:
            continue
        used.add(out_tx.id)
        used.add(in_tx.id)
        pairs.append((out_tx, in_tx, score))
    return pairs


def _cascade_flag(db, tx, field: str, value) -> None:
    """Split children inherit the parent's report flags."""
    if tx.is_split:
        for child in db.query(Transaction).filter(
                Transaction.parent_id == tx.id).all():
            setattr(child, field, value)


def set_excluded(db, tx, excluded: bool) -> None:
    tx.excluded_from_reports = excluded
    _cascade_flag(db, tx, "excluded_from_reports", excluded)


def set_internal_manual(db, tx, internal: bool,
                        counterpart=None) -> None:
    """Nick's decision — persisted in transfer_override, wins over auto."""
    if internal:
        tx.internal_transfer = True
        tx.transfer_source = "manual"
        tx.transfer_override = "internal"
        if counterpart is not None:
            tx.transfer_counterpart_id = counterpart.id
            counterpart.internal_transfer = True
            counterpart.transfer_source = "manual"
            counterpart.transfer_override = "internal"
            counterpart.transfer_counterpart_id = tx.id
            _cascade_flag(db, counterpart, "internal_transfer", True)
    else:
        # Unmarking one leg unmarks the pair, and both sides remember
        # "not internal" so detection never re-pairs them.
        partner = counterpart
        if partner is None and tx.transfer_counterpart_id:
            partner = db.get(Transaction, tx.transfer_counterpart_id)
        for leg in [tx] + ([partner] if partner is not None else []):
            leg.internal_transfer = False
            leg.transfer_source = None
            leg.transfer_override = "not_internal"
            leg.transfer_counterpart_id = None
            _cascade_flag(db, leg, "internal_transfer", False)
        return
    _cascade_flag(db, tx, "internal_transfer", internal)


def reset_transfer_decision(db, tx) -> None:
    """Forget Nick's override + any auto mark; detection re-decides."""
    partner = None
    if tx.transfer_counterpart_id:
        partner = db.get(Transaction, tx.transfer_counterpart_id)
    for leg in [tx] + ([partner] if partner is not None else []):
        leg.internal_transfer = False
        leg.transfer_source = None
        leg.transfer_override = None
        leg.transfer_counterpart_id = None
        _cascade_flag(db, leg, "internal_transfer", False)


def apply_transfer_detection(db, window_days: int = 3) -> dict:
    """(Re)run auto-detection over all transactions. Caller commits.

    Previous auto marks are cleared and re-decided; manual overrides are
    preserved. Returns counts for the review UI.
    """
    # Clear previous auto decisions (manual marks untouched).
    auto = db.query(Transaction).filter(
        Transaction.transfer_source.in_(["auto_pair", "auto_one_sided"]),
        Transaction.transfer_override.is_(None),
    ).all()
    for tx in auto:
        tx.internal_transfer = False
        tx.transfer_source = None
        tx.transfer_counterpart_id = None
        _cascade_flag(db, tx, "internal_transfer", False)
    db.flush()

    accounts = db.query(Account).all()
    labels = _account_labels(accounts)
    candidates = [
        tx for tx in db.query(Transaction).filter(
            Transaction.parent_id.is_(None),
            Transaction.is_split == False,  # noqa: E712
        ).all()
        if tx.transfer_override != "not_internal"
        and not tx.internal_transfer  # manual marks already decided
    ]

    pairs = find_transfer_pairs(candidates, accounts, window_days)
    paired_ids: set[int] = set()
    for out_tx, in_tx, _score in pairs:
        for leg, partner in ((out_tx, in_tx), (in_tx, out_tx)):
            leg.internal_transfer = True
            leg.transfer_source = "auto_pair"
            leg.transfer_counterpart_id = partner.id
            _cascade_flag(db, leg, "internal_transfer", True)
            paired_ids.add(leg.id)

    one_sided = 0
    for tx in candidates:
        if tx.id in paired_ids:
            continue
        if transfer_signal(tx, labels) >= 3:
            tx.internal_transfer = True
            tx.transfer_source = "auto_one_sided"
            tx.transfer_counterpart_id = None
            _cascade_flag(db, tx, "internal_transfer", True)
            one_sided += 1

    db.flush()
    return {
        "pairs": len(pairs),
        "one_sided": one_sided,
        "marked": len(paired_ids) + one_sided,
        "window_days": window_days,
    }


def transfer_review_items(db) -> list[dict]:
    """Auto/manual internal transfers as reviewable items (pairs merged)."""
    txs = db.query(Transaction).filter(
        Transaction.internal_transfer == True,  # noqa: E712
        Transaction.parent_id.is_(None),
    ).order_by(Transaction.date.desc(), Transaction.id.desc()).all()
    by_id = {t.id: t for t in txs}
    seen: set[int] = set()
    items = []
    for tx in txs:
        if tx.id in seen:
            continue
        partner = by_id.get(tx.transfer_counterpart_id) \
            if tx.transfer_counterpart_id else None
        seen.add(tx.id)
        if partner is not None:
            seen.add(partner.id)
            out_tx = tx if tx.direction == "out" else partner
            in_tx = partner if tx.direction == "out" else tx
        else:
            out_tx = tx if tx.direction == "out" else None
            in_tx = tx if tx.direction == "in" else None
        items.append({
            "id": tx.id,
            "amount": abs(tx.amount),
            "source": tx.transfer_source,
            "out_transaction": out_tx,
            "in_transaction": in_tx,
        })
    return items
