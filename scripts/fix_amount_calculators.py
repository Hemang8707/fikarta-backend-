"""Calculators named after an amount ("15000 Loan", "10 Lakh Loan", "Medical Emergency 1 Lakh Loan") start at that
amount, and their range always includes it. Before this fix they all started at Rs 2 lakh with a Rs 15 lakh cap.

Usage: python scripts/fix_amount_calculators.py [path/to/fikarta.db]   (idempotent)
"""
import re
import sqlite3
import sys

DB = sys.argv[1] if len(sys.argv) > 1 else "db/fikarta.db"


def named_amount(name: str):
    n = name.lower().replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(crore|cr|lakh|lac|k)\b", n)
    if m:
        v = float(m.group(1)) * {"crore": 1e7, "cr": 1e7, "lakh": 1e5, "lac": 1e5, "k": 1e3}[m.group(2)]
        return int(v)
    # a plain number counts only next to "loan"/"instant" or as the whole name ("50000"), never a year (1900-2099)
    m = re.search(r"(?:^|\b(?:emergency|loan|business loan)\s+)(\d{4,8})(?=\s+(?:loan|instant|without|low|on)\b|$)", n)
    if not m:
        return None
    v = int(m.group(1))
    at_end = m.end(1) == len(n.rstrip())
    return None if (1900 <= v <= 2099 and at_end and n.strip() != m.group(1)) else v  # "... Loan 2026" is a year


c = sqlite3.connect(DB)
rows = c.execute("SELECT id, name, default_amount, min_amount, max_amount FROM calculators").fetchall()
changed = 0
for cid, name, dflt, lo, hi in rows:
    amt = named_amount(name or "")
    if not amt or amt < 1000:
        continue
    new_lo = min(lo or amt, amt)
    new_hi = max(hi or amt, amt)
    if (dflt, lo, hi) != (amt, new_lo, new_hi):
        c.execute("UPDATE calculators SET default_amount=?, min_amount=?, max_amount=? WHERE id=?", (amt, new_lo, new_hi, cid))
        changed += 1
c.commit()
print(f"calculators fixed: {changed}")
for r in c.execute("SELECT name, default_amount, min_amount, max_amount FROM calculators WHERE name IN ('15000 Loan','10 Lakh Loan','25 Lakh Loan','Medical Emergency 1 Lakh Loan')"):
    print(r)
