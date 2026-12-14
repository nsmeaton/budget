#!/usr/bin/env python3
"""Export all Budget app transactions to CSV.

Run on drpi:  python3 export-transactions.py [path-to-budget.db]
Writes transactions-export.csv in the current directory.
"""
import csv
import os
import sqlite3
import sys

CANDIDATES = [
    os.path.join(os.environ.get("BUDGET_DATA_DIR", ""), "budget.db"),
    os.path.expanduser("~/budget/data/budget.db"),
    os.path.expanduser("~/budget/backend/data/budget.db"),
]

db_path = sys.argv[1] if len(sys.argv) > 1 else next(
    (p for p in CANDIDATES if p and os.path.exists(p)), None
)
if not db_path:
    sys.exit("budget.db not found — pass its path as an argument")

con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
con.row_factory = sqlite3.Row

rows = con.execute(
    """
    SELECT t.id, t.date, a.bank_name, a.account_name, t.description,
           t.amount, t.balance, t.direction, t.flow_type, t.income_type,
           t.tier, c.name AS category, t.item, t.is_split, t.parent_id
    FROM transactions t
    LEFT JOIN accounts a ON a.id = t.account_id
    LEFT JOIN categories c ON c.id = t.category_id
    ORDER BY t.date, t.id
    """
).fetchall()

out = "transactions-export.csv"
with open(out, "w", newline="", encoding="utf-8") as f:
    writer = csv.writer(f)
    writer.writerow(rows[0].keys() if rows else
                    ["id", "date", "bank_name", "account_name", "description",
                     "amount", "balance", "direction", "flow_type",
                     "income_type", "tier", "category", "item", "is_split",
                     "parent_id"])
    for row in rows:
        writer.writerow(list(row))

print(f"{len(rows)} transactions from {db_path} -> {out}")
if rows:
    print(f"Date range: {rows[0]['date']} to {rows[-1]['date']}")
