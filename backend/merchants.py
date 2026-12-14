"""UK merchant knowledge base for recurring-payment classification.

Bundled data lives in merchants.json (plain, maintainable): each entry maps
normalised-payee patterns to a merchant name, suggested category/tier, and
the expected cadence/payment type. Detection consults this to label and
classify known originators (energy, water, council tax, telecoms, insurers,
streaming, gyms, charities...) instead of inferring everything from pattern
alone. Unknown payees fall back to pure inference.

Matching: a plain pattern matches when all its tokens appear in the
normalised payee; a pattern prefixed ``re:`` is a regex searched in the
payee. The most specific match wins (more pattern tokens, then longer
pattern), so "SKY MOBILE" beats "SKY" and "AMAZON MUSIC" beats nothing
generic. Expected cadence/payment type are priors only — detected data
always wins.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

_DATA_PATH = os.path.join(os.path.dirname(__file__), "merchants.json")


@dataclass(frozen=True)
class Merchant:
    name: str
    patterns: tuple
    category: Optional[str] = None
    tier: Optional[str] = None
    cadence: Optional[str] = None
    payment_type: Optional[str] = None
    sector: Optional[str] = None


@dataclass(frozen=True)
class MerchantMatch:
    merchant: Merchant
    pattern: str
    specificity: tuple  # (token count, pattern length) — higher wins


@lru_cache(maxsize=1)
def load_merchants(path: str = _DATA_PATH) -> tuple:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return tuple(
        Merchant(
            name=entry["name"],
            patterns=tuple(entry.get("patterns", [])),
            category=entry.get("category"),
            tier=entry.get("tier"),
            cadence=entry.get("cadence"),
            payment_type=entry.get("payment_type"),
            sector=entry.get("sector"),
        )
        for entry in data.get("merchants", [])
    )


def _pattern_match(pattern: str, payee_key: str, payee_tokens: set) -> Optional[tuple]:
    """Specificity tuple if `pattern` matches the payee, else None."""
    if pattern.startswith("re:"):
        if re.search(pattern[3:], payee_key):
            # Regexes (generic patterns like council tax) are deliberately
            # less specific than any literal token pattern.
            return (0, len(pattern))
        return None
    tokens = pattern.upper().split()
    if tokens and all(t in payee_tokens for t in tokens):
        return (len(tokens), len(pattern))
    return None


def match_merchant(payee_key: str, merchants: Optional[tuple] = None) -> Optional[MerchantMatch]:
    """Best merchant match for a normalised payee key, or None."""
    if not payee_key:
        return None
    payee_tokens = set(payee_key.upper().split())
    best: Optional[MerchantMatch] = None
    for merchant in merchants if merchants is not None else load_merchants():
        for pattern in merchant.patterns:
            specificity = _pattern_match(pattern, payee_key.upper(), payee_tokens)
            if specificity and (best is None or specificity > best.specificity):
                best = MerchantMatch(merchant=merchant, pattern=pattern,
                                     specificity=specificity)
    return best
