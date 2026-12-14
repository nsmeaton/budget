"""Recurring-payment detection.

Pure functions over transaction-like objects (date, description, amount,
direction, account_id, category_id, tier). No account data leaves the app:
detection runs against the local SQLite database and only ever *suggests*
recurring payments — Nick confirms or dismisses each one.

Cadences: weekly, fortnightly, four_weekly, monthly, quarterly, annual.
Monthly/quarterly/annual matching understands UK direct-debit behaviour:
a nominal day-of-month that lands on a weekend shifts to the next working
day, and a 30th/31st payment clamps to the last day of shorter months
(February especially).
"""
from __future__ import annotations

import calendar
import difflib
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from .merchants import match_merchant

CADENCE_PERIODS_PER_YEAR = {
    "weekly": 52,
    "fortnightly": 26,
    "four_weekly": 13,
    "monthly": 12,
    "quarterly": 4,
    "annual": 1,
}

# Day-based cadences: nominal gap and tolerance in days.
_DAY_CADENCES = {
    "weekly": (7, 2),
    "fortnightly": (14, 3),
    "four_weekly": (28, 3),
}
# Month-based cadences: step in calendar months.
_MONTH_CADENCES = {
    "monthly": 1,
    "quarterly": 3,
    "annual": 12,
}

_MARKER_PATTERNS = [
    ("direct_debit", re.compile(r"\b(DIRECT DEBIT|D/D|DD)\b")),
    ("standing_order", re.compile(r"\b(STANDING ORDER|STO|S/O)\b")),
    ("card", re.compile(r"\b(CARD PAYMENT|VIS|VISA|DEBIT CARD|POS)\b")),
]


def payment_type_from(description: str) -> str:
    upper = description.upper()
    for name, pattern in _MARKER_PATTERNS:
        if pattern.search(upper):
            return name
    return "other"


def normalise_payee(description: str) -> str:
    """Reduce a raw bank description to a stable payee key.

    Uppercase, drop payment-type markers, reference numbers, dates and
    card suffixes so the same payee groups together month after month.
    """
    text = description.upper()
    # Payment-type markers
    text = re.sub(r"\b(DIRECT DEBIT|STANDING ORDER|CARD PAYMENT|DEBIT CARD)\b", " ", text)
    text = re.sub(r"\b(D/D|S/O|DD|STO|VIS|VISA|POS|BGC|FPI|FPO|TFR|CR|DR)\b", " ", text)
    # Dates like 12/03, 12-03-2026, 12MAR26
    text = re.sub(r"\b\d{1,2}[/-]\d{1,2}([/-]\d{2,4})?\b", " ", text)
    text = re.sub(
        r"\b\d{1,2}(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{0,4}\b", " ", text
    )
    # Long digit runs (references, account numbers) and masked card numbers
    text = re.sub(r"[*xX]{2,}\d*", " ", text)
    text = re.sub(r"\b\d{4,}\b", " ", text)
    # Short trailing numbers (store numbers etc.) — only at the end
    text = re.sub(r"(\s+\d{1,3})+\s*$", " ", text)
    # Punctuation separators banks sprinkle in
    text = re.sub(r"[^A-Z0-9& ]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or description.upper().strip()


# Tokens that carry no payee identity: company suffixes, channel/domain
# words and generic billing vocabulary. Stripping them lets variants like
# "NETFLIX COM", "NETFLIX INTERNATIONAL" and "NETFLIX" collapse to one core.
_GENERIC_TOKENS = {
    "COM", "CO", "UK", "LTD", "LIMITED", "PLC", "LLP", "INC", "INTERNATIONAL",
    "INTL", "PAYMENTS", "PAYMENT", "SUBSCRIPTION", "SUBSCRIPTIONS", "ONLINE",
    "DIGITAL", "SERVICES", "SERVICE", "GROUP", "HOLDINGS", "THE", "AND",
    "FOR", "GB", "GBR",
}


def core_tokens(payee_key: str) -> frozenset:
    """Identity-bearing tokens of a normalised payee key."""
    tokens = [t for t in payee_key.upper().split() if t not in _GENERIC_TOKENS]
    return frozenset(tokens or payee_key.upper().split())


def same_payee(key_a: str, key_b: str) -> bool:
    """Whether two normalised payee keys are variants of the same payee.

    Deliberately conservative — over-merging two distinct subscriptions is
    worse than leaving a variant separate (Nick can still confirm both):
    - identical core tokens (generic/company tokens stripped), or
    - both match the same merchant in the knowledge base, or
    - token Jaccard >= 0.75 (at most one differing token in four), or
    - near-identical strings (difflib >= 0.90) sharing a first token
      (typos / truncation variants).
    Subset alone is NOT enough: "SKY" vs "SKY MOBILE" and "AMAZON PRIME"
    vs "AMAZON MUSIC" stay separate.
    """
    if key_a == key_b:
        return True
    core_a, core_b = core_tokens(key_a), core_tokens(key_b)
    if core_a == core_b:
        return True
    match_a, match_b = match_merchant(key_a), match_merchant(key_b)
    if match_a and match_b and match_a.merchant.name == match_b.merchant.name:
        return True
    union = core_a | core_b
    if union and len(core_a & core_b) / len(union) >= 0.75:
        return True
    tokens_a, tokens_b = key_a.upper().split(), key_b.upper().split()
    if tokens_a and tokens_b and tokens_a[0] == tokens_b[0]:
        ratio = difflib.SequenceMatcher(
            None, " ".join(sorted(core_a)), " ".join(sorted(core_b))
        ).ratio()
        if ratio >= 0.90:
            return True
    return False


def _merge_variant_groups(groups: dict) -> dict:
    """Union-find merge of {(payee_key, account, direction): txs} groups
    whose payee keys are variants of each other (same account/direction).

    Returns {(canonical_key, account, direction): (txs, [alias keys])}.
    Canonical key: merchant name uppercased when the KB recognises the
    payee, else the shortest core-token form among the variants.
    """
    keys = list(groups.keys())
    parent = {k: k for k in keys}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for i, key_a in enumerate(keys):
        for key_b in keys[i + 1:]:
            if key_a[1:] != key_b[1:]:  # different account or direction
                continue
            if same_payee(key_a[0], key_b[0]):
                parent[find(key_b)] = find(key_a)

    merged: dict[tuple, tuple] = {}
    clusters: dict[tuple, list] = defaultdict(list)
    for key in keys:
        clusters[find(key)].append(key)
    for cluster_keys in clusters.values():
        account_id, direction = cluster_keys[0][1], cluster_keys[0][2]
        aliases = sorted(k[0] for k in cluster_keys)
        merchant = next(
            (m for k in cluster_keys if (m := match_merchant(k[0]))), None
        )
        if merchant:
            canonical = merchant.merchant.name.upper()
        else:
            # Shortest original variant (fewest tokens, then shortest) —
            # a single-variant group keeps its exact normalised key.
            canonical = min(aliases, key=lambda s: (len(s.split()), len(s)))
        txs = [tx for k in cluster_keys for tx in groups[k]]
        merged[(canonical, account_id, direction)] = (txs, aliases)
    return merged


def _clamp_day(year: int, month: int, day: int) -> date:
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day, last))


def _shift_off_weekend(d: date) -> date:
    """UK direct debits due Sat/Sun leave the next working day."""
    if d.weekday() == 5:  # Saturday -> Monday
        return d + timedelta(days=2)
    if d.weekday() == 6:  # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def _add_months(d: date, months: int, nominal_day: Optional[int] = None) -> date:
    total = (d.year * 12 + (d.month - 1)) + months
    year, month = divmod(total, 12)
    return _clamp_day(year, month + 1, nominal_day or d.day)


def _expected_monthly_date(year: int, month: int, nominal_day: int) -> date:
    return _shift_off_weekend(_clamp_day(year, month, nominal_day))


@dataclass
class CadenceFit:
    cadence: str
    score: float  # 0..1, share of occurrences explained
    typical_day: Optional[int] = None
    typical_weekday: Optional[int] = None
    missed: int = 0  # expected occurrences with no transaction


def _fit_day_cadence(dates: list[date], cadence: str) -> Optional[CadenceFit]:
    nominal, tolerance = _DAY_CADENCES[cadence]
    if len(dates) < 2:
        return None
    matched = 0
    missed = 0
    for prev, cur in zip(dates, dates[1:]):
        gap = (cur - prev).days
        # Allow one missed occurrence (gap ~= 2 periods)
        periods = round(gap / nominal)
        if periods in (1, 2) and abs(gap - periods * nominal) <= tolerance:
            matched += 1
            missed += periods - 1
    score = matched / (len(dates) - 1)
    weekday = Counter(d.weekday() for d in dates).most_common(1)[0][0]
    return CadenceFit(cadence, score, typical_weekday=weekday, missed=missed)


def _fit_month_cadence(dates: list[date], cadence: str) -> Optional[CadenceFit]:
    step = _MONTH_CADENCES[cadence]
    if len(dates) < 2:
        return None
    best: Optional[CadenceFit] = None
    # Try every nominal day; the true one explains (almost) every date,
    # allowing weekend shift, month-end clamping and ±1 day for bank holidays.
    for nominal_day in range(1, 32):
        matched = 0
        for d in dates:
            expected = _expected_monthly_date(d.year, d.month, nominal_day)
            # A 30th/31st payment due at a weekend can shift into the
            # next month (e.g. Sat 31 May -> Mon 2 Jun).
            prev = _add_months(d, -1, nominal_day=nominal_day)
            expected_prev = _expected_monthly_date(prev.year, prev.month, nominal_day)
            if abs((d - expected).days) <= 1 or abs((d - expected_prev).days) <= 1:
                matched += 1
        # Successive occurrences must also be `step` months apart
        # (one missed occurrence = 2 steps is allowed).
        gap_ok = 0
        missed = 0
        for prev, cur in zip(dates, dates[1:]):
            month_gap = (cur.year - prev.year) * 12 + (cur.month - prev.month)
            if month_gap == step:
                gap_ok += 1
            elif month_gap == 2 * step:
                gap_ok += 1
                missed += 1
        date_score = matched / len(dates)
        gap_score = gap_ok / (len(dates) - 1)
        score = min(date_score, gap_score)
        if best is None or score > best.score:
            best = CadenceFit(cadence, score, typical_day=nominal_day, missed=missed)
    return best


def infer_cadence(dates: list[date]) -> Optional[CadenceFit]:
    """Best-fitting cadence for a sorted list of occurrence dates, or None."""
    if len(dates) < 2:
        return None
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    if statistics.median(gaps) < 5:
        return None  # too frequent to call recurring (daily spending)

    fits = []
    for cadence in _DAY_CADENCES:
        fit = _fit_day_cadence(dates, cadence)
        if fit:
            fits.append(fit)
    for cadence in _MONTH_CADENCES:
        fit = _fit_month_cadence(dates, cadence)
        if fit:
            fits.append(fit)

    # Prefer the fit explaining the most; break ties toward month-based
    # cadences (a true monthly DD also fits four_weekly tolerably, but its
    # day-of-month stability gives it away), then toward longer periods.
    priority = {"annual": 5, "quarterly": 4, "monthly": 3,
                "four_weekly": 2, "fortnightly": 1, "weekly": 0}
    fits.sort(key=lambda f: (round(f.score, 3), priority[f.cadence]), reverse=True)
    best = fits[0]
    # Require most gaps explained; with only 2 occurrences the single gap
    # must fit exactly (provisional suggestion).
    if best.score < 0.7:
        return None
    return best


def next_expected_date(fit: CadenceFit, last_seen: date) -> date:
    if fit.cadence in _DAY_CADENCES:
        nominal, _ = _DAY_CADENCES[fit.cadence]
        return last_seen + timedelta(days=nominal)
    step = _MONTH_CADENCES[fit.cadence]
    nxt = _add_months(last_seen, step, nominal_day=fit.typical_day)
    return _expected_monthly_date(nxt.year, nxt.month, fit.typical_day or nxt.day)


def advance_expected(fit: CadenceFit, expected: date) -> date:
    """The occurrence after `expected` (used to roll past missed payments)."""
    if fit.cadence in _DAY_CADENCES:
        nominal, _ = _DAY_CADENCES[fit.cadence]
        return expected + timedelta(days=nominal)
    step = _MONTH_CADENCES[fit.cadence]
    nxt = _add_months(expected, step, nominal_day=fit.typical_day)
    return _expected_monthly_date(nxt.year, nxt.month, fit.typical_day or nxt.day)


@dataclass
class Detection:
    payee_key: str
    display_name: str
    account_id: int
    direction: str
    cadence: str
    payment_type: str
    amount_behaviour: str
    typical_day: Optional[int]
    typical_weekday: Optional[int]
    occurrence_count: int
    amount_median: float
    amount_min: float
    amount_max: float
    amount_latest: float
    annualised_cost: float
    confidence: float
    provisional: bool
    price_rise: bool
    first_seen: date
    last_seen: date
    next_expected: date
    category_id: Optional[int]
    tier: Optional[str]
    transaction_ids: list[int] = field(default_factory=list)
    # Variant payee keys merged into this detection (fuzzy grouping)
    aliases: list[str] = field(default_factory=list)
    # Merchant knowledge-base classification, when recognised
    merchant_name: Optional[str] = None
    suggested_category: Optional[str] = None
    sector: Optional[str] = None


def _amount_behaviour(amounts: list[float]) -> str:
    if max(amounts) - min(amounts) <= 0.01:
        return "fixed"
    median = statistics.median(amounts)
    if median and (max(amounts) - min(amounts)) / median <= 0.04:
        return "near_fixed"
    return "variable"


def _confidence(fit: CadenceFit, count: int, behaviour: str,
                merchant=None) -> float:
    score = 0.45 * fit.score
    score += 0.35 * min(count, 6) / 6
    score += {"fixed": 0.2, "near_fixed": 0.15, "variable": 0.05}[behaviour]
    if merchant is not None:
        # A recognised UK originator is strong evidence on its own;
        # extra when the observed cadence matches the expected one.
        score += 0.08
        if merchant.cadence and merchant.cadence == fit.cadence:
            score += 0.04
    if count == 2:
        # Provisional: never over-claim, even for a known merchant.
        score = min(score, 0.65 if merchant is not None else 0.55)
    return round(min(score, 1.0), 3)


def detect_recurring(transactions, include_transfers: bool = False,
                     include_income: bool = False) -> list[Detection]:
    """Group transactions and return recurring-payment detections.

    Split children and (by default) internal transfers and income are
    excluded. Groups are per (normalised payee, account, direction), so the
    same payee on Co-op and Monzo stays two separate recurring payments.
    Variant descriptions of one payee (fuzzy token matching / same known
    merchant) are merged within an account; known UK merchants are labelled
    and classified from the knowledge base.
    """
    groups: dict[tuple, list] = defaultdict(list)
    for tx in transactions:
        if tx.parent_id is not None or tx.is_split:
            continue
        if getattr(tx, "excluded_from_reports", False):
            continue
        if not include_transfers and (
                tx.tier == "Transfer"
                or getattr(tx, "internal_transfer", False)):
            continue
        if not include_income and tx.direction == "in":
            continue
        key = (normalise_payee(tx.description), tx.account_id, tx.direction)
        groups[key].append(tx)

    detections = []
    for (payee_key, account_id, direction), (txs, aliases) in \
            _merge_variant_groups(groups).items():
        if len(txs) < 2:
            continue
        txs.sort(key=lambda t: (t.date, t.id))
        dates = [t.date for t in txs]
        fit = infer_cadence(dates)
        if fit is None:
            continue

        amounts = [abs(t.amount) for t in txs]
        behaviour = _amount_behaviour(amounts)
        median = statistics.median(amounts)
        latest = amounts[-1]
        earlier_median = statistics.median(amounts[:-1]) if len(amounts) > 2 else None
        price_rise = bool(
            earlier_median
            and latest - earlier_median > max(0.5, 0.02 * earlier_median)
        )

        category_ids = [t.category_id for t in txs if t.category_id]
        tiers = [t.tier for t in txs if t.tier]
        payment_types = [payment_type_from(t.description) for t in txs]
        payment_type = Counter(payment_types).most_common(1)[0][0]
        # Display name: most common raw description, markers stripped
        raw = Counter(t.description.strip() for t in txs).most_common(1)[0][0]

        # Merchant knowledge base: label/classify known originators.
        merchant_match = match_merchant(payee_key) or next(
            (m for a in aliases if (m := match_merchant(a))), None
        )
        merchant = merchant_match.merchant if merchant_match else None
        if merchant and payment_type == "other" and merchant.payment_type:
            payment_type = merchant.payment_type

        detections.append(Detection(
            payee_key=payee_key,
            display_name=merchant.name if merchant
            else (payee_key.title() if raw.isupper() else raw),
            account_id=account_id,
            direction=direction,
            cadence=fit.cadence,
            payment_type=payment_type,
            amount_behaviour=behaviour,
            typical_day=fit.typical_day,
            typical_weekday=fit.typical_weekday,
            occurrence_count=len(txs),
            amount_median=round(median, 2),
            amount_min=round(min(amounts), 2),
            amount_max=round(max(amounts), 2),
            amount_latest=round(latest, 2),
            annualised_cost=round(median * CADENCE_PERIODS_PER_YEAR[fit.cadence], 2),
            confidence=_confidence(fit, len(txs), behaviour, merchant),
            provisional=len(txs) == 2,
            price_rise=price_rise,
            first_seen=dates[0],
            last_seen=dates[-1],
            next_expected=next_expected_date(fit, dates[-1]),
            category_id=Counter(category_ids).most_common(1)[0][0] if category_ids else None,
            tier=(Counter(tiers).most_common(1)[0][0] if tiers
                  else (merchant.tier if merchant else None)),
            transaction_ids=[t.id for t in txs],
            aliases=aliases,
            merchant_name=merchant.name if merchant else None,
            suggested_category=merchant.category if merchant else None,
            sector=merchant.sector if merchant else None,
        ))

    detections.sort(key=lambda d: d.annualised_cost, reverse=True)
    return detections
