"""Replace promotional filler verdicts on comparison pages with factual ones, in place (old text kept in the ledger).

25 comparisons had the verdict "Fikarta AI Loan Agent compares100+ lenders..." (broken text and a claim we cannot back).
New verdict: when both sides publish a starting rate (lenders table or the lender's own offer page), which one is lower;
otherwise a neutral line pointing to the Key Fact Statement.

Usage: python scripts/fix_comparisons.py [db] [--apply]
"""
import datetime as dt
import json
import pathlib
import re
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DB = next((a for a in sys.argv[1:] if not a.startswith("--")), str(ROOT / "db" / "fikarta.db"))
APPLY = "--apply" in sys.argv
TODAY = dt.date.today().isoformat()
offers = [o for o in json.loads((ROOT / "server" / "data" / "lender_offers.json").read_text(encoding="utf-8")) if o["product"] == "personal_loan"]
ALIAS = {"pnb": "punjab-national-bank", "aditya-birla-finance": "aditya-birla-capital"}
c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
lenders = {r["slug"]: dict(r) for r in c.execute("SELECT slug, name, min_rate FROM lenders")}
apps = {r["slug"]: r["name"] for r in c.execute("SELECT slug, name FROM loan_apps")}


def side(slug):
    if slug in lenders:
        return lenders[slug]["name"], lenders[slug]["min_rate"]
    key = ALIAS.get(slug, slug)
    for o in offers:
        if o["slug"] == key or re.sub(r"[^a-z0-9]", "", o["lender"].lower()) == key.replace("-", ""):
            return o["lender"], o.get("rate_min")
    if slug in apps:
        return apps[slug], None
    return slug.replace("-", " ").title(), None


n = 0
for r in c.execute("SELECT slug, lender_a_slug, lender_b_slug, verdict FROM comparisons").fetchall():
    v = r["verdict"] or ""
    if not ("Loan Agent" in v or "100+" in v or "One click" in v):
        continue
    (an, ar), (bn, br) = side(r["lender_a_slug"]), side(r["lender_b_slug"])
    if isinstance(ar, (int, float)) and isinstance(br, (int, float)) and ar != br:
        lo, hi = ((an, ar), (bn, br)) if ar < br else ((bn, br), (an, ar))
        new = f"{lo[0]} publishes the lower starting rate ({lo[1]:g}% vs {hi[1]:g}%). Your own rate depends on your credit profile."
    else:
        new = f"Compare what {an} and {bn} publish below. The binding rate and fees are in each lender's Key Fact Statement."
    n += 1
    print(r["slug"], "->", new)
    if APPLY:
        c.execute("UPDATE comparisons SET verdict = ? WHERE slug = ?", (new, r["slug"]))
        c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on) VALUES('comparisons',?,'verdict',?,?,'updated',?,?)
                     ON CONFLICT(tbl,row_key,field) DO UPDATE SET new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url, checked_on=excluded.checked_on""",
                  (r["slug"], v, new, "lenders table / lender_offers.json (promotional filler removed)", TODAY))
if APPLY:
    c.commit()
print(("APPLIED " if APPLY else "DRY RUN ") + str(n))
