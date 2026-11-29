"""Write the website's per-calculator files (public/data/calculators/<slug>.json) from the verified database.

Every file carries:
  * kind: "lender" (a real RBI-regulated lender) or "topic" (a purpose / amount / concept calculator, not a lender)
  * verified: {field: {"source": ..., "checked_on": ...}} from the data_verification ledger. The page states a rate or
    fee as the lender's only when it is in this map; otherwise it says the lender has not published one.
  * faqs: rebuilt from verified values only (no template figures presented as the lender's terms).

A slider default outside the lender's verified range is moved to the start of the range (logged in the ledger).

Usage: python export/export_calculators.py <db> <out_dir> [--fix-db]
"""
import datetime as dt
import json
import os
import re
import sqlite3
import sys

DB, OUT = sys.argv[1], sys.argv[2]
FIX = "--fix-db" in sys.argv
TODAY = dt.date.today().isoformat()
os.makedirs(OUT, exist_ok=True)

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
ver = {}
for r in c.execute("""SELECT row_key, field, source_url, checked_on, new_value FROM data_verification
                      WHERE tbl='calculators' AND status IN ('updated','confirmed') AND source_url IS NOT NULL"""):
    s = r["source_url"]
    if s.startswith(("not a lender", "domain does not exist")) or r["new_value"] in (None, ""):
        continue
    ver.setdefault(r["row_key"], {})[r["field"]] = {"source": s, "checked_on": r["checked_on"]}


def site_name(u):
    return re.sub(r"^https?://(www\.)?", "", u or "").split("/")[0] if (u or "").startswith("http") else u


def faqs(d, v, lender):
    n = d["name"]
    out = []
    if not lender:
        out.append({"q": f"Which interest rate should I use for a {n.lower()} loan?",
                    "a": "Use the rate in your sanction letter or Key Fact Statement (KFS). RBI requires lenders to give you a KFS "
                         "with the annual percentage rate (APR) and all charges before you sign, so you can compare offers."})
        out.append({"q": "Is the EMI shown here exact?",
                    "a": "Yes for the amount, rate and tenure you enter: it uses the standard reducing-balance formula. "
                         "Fees and insurance are not included; add them from your KFS for the full cost."})
        out.append({"q": "Where can I complain about a lender?",
                    "a": "First write to the lender's grievance officer. If there is no reply in 30 days, or the reply does not resolve it, "
                         "file a complaint free on the RBI Complaint Management System (cms.rbi.org.in) under the RBI Integrated Ombudsman Scheme."})
        return out
    if "rate_range" in v or "min_rate" in v:
        src = (v.get("rate_range") or v.get("min_rate"))
        hi = f" to {d['max_rate']:g}%" if (d.get("max_rate") and "max_rate" in v) else ""
        out.append({"q": f"What interest rate does {n} charge?",
                    "a": f"{n} publishes rates from {d['min_rate']:g}%{hi} a year (source: {site_name(src['source'])}, checked {src['checked_on']}). "
                         "Your rate depends on your credit score, income and the loan amount; the binding rate is in your Key Fact Statement."})
    else:
        out.append({"q": f"What interest rate does {n} charge?",
                    "a": f"We could not find a rate {n} publishes, so we do not show one. Use the rate in your sanction letter or Key Fact Statement, "
                         "which RBI requires the lender to give you before you sign."})
    if "processing_fee" in v:
        out.append({"q": f"What is {n}'s processing fee?",
                    "a": f"{d['processing_fee']} (source: {site_name(v['processing_fee']['source'])}, checked {v['processing_fee']['checked_on']})."})
    out.append({"q": f"How do I complain to {n}?",
                "a": (f"Write to {n} at {d['gro_email']} (the email {n} has registered with RBI). " if d.get("gro_email") else f"Write to {n}'s grievance officer (listed on its website). ")
                     + "If there is no reply in 30 days, or the reply does not resolve it, complain free on the RBI Complaint Management System (cms.rbi.org.in)."})
    return out


mismatch = {r[0] for r in c.execute("SELECT row_key FROM data_verification WHERE tbl='calculators' AND field='official_url' AND status='mismatch'")}
COMBINED = sys.argv[3] if len(sys.argv) > 3 and not sys.argv[3].startswith("--") else None  # public/data/all_calculators.json
combined = {}
n_files = n_fixed = 0
for r in c.execute("SELECT * FROM calculators").fetchall():
    d = dict(r)
    v = ver.get(d["slug"], {})
    lender = d["calc_type"] == "institution" and bool(d.get("cor_number"))
    if d["calc_type"] == "institution":
        lo, hi, dflt = d.get("min_rate"), d.get("max_rate"), d.get("default_rate")
        if ("rate_range" in v or "min_rate" in v) and lo and dflt is not None and not (lo <= dflt <= (hi or 99)):
            d["default_rate"] = lo
            n_fixed += 1
            if FIX:
                c.execute("UPDATE calculators SET default_rate=? WHERE id=?", (lo, d["id"]))
                c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on)
                             VALUES('calculators',?,'default_rate',?,?,'updated',?,?) ON CONFLICT(tbl,row_key,field) DO UPDATE SET
                             new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url, checked_on=excluded.checked_on""",
                          (d["slug"], str(dflt), str(lo), (v.get("rate_range") or v.get("min_rate"))["source"], TODAY))
        if d["slug"] in mismatch:
            d["official_url"] = None  # the page at that address does not name this lender; kept in the database, not shown
        d["kind"] = "lender" if lender else "topic"
        d["verified"] = v
        d["faqs"] = faqs(d, v, lender)
        d["faqs_json"] = json.dumps(d["faqs"], ensure_ascii=False)
    else:
        d["kind"] = "product"
        d["verified"] = v
        try:
            d["faqs"] = json.loads(d.get("faqs_json") or "[]")
        except Exception:
            d["faqs"] = []
    with open(os.path.join(OUT, d["slug"] + ".json"), "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
    combined[d["slug"]] = d
    n_files += 1
if FIX:
    c.commit()
if COMBINED:
    with open(COMBINED, "w", encoding="utf-8") as f:
        json.dump(combined, f, ensure_ascii=False)
print({"files": n_files, "default_rate_fixed": n_fixed, "with_verified_rate": sum(1 for x in ver.values() if "rate_range" in x or "min_rate" in x),
       "with_verified_fee": sum(1 for x in ver.values() if "processing_fee" in x)})
