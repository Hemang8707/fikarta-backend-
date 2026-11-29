"""Cross-verify content against official sources and UPDATE values in place. Nothing is deleted.

Rules
  * A value is changed only when a verified source gives the real figure (server/data/lender_offers.json: every number
    confirmed on the lender's own website). Otherwise the current value is kept.
  * Every check is written to the `data_verification` ledger: table, row, field, old value, new value, source, date,
    status = 'updated' (corrected from source) | 'confirmed' (already matched) | 'pending' (no official source yet).
  * Prose that quotes a lender's rate or amount (comparisons, amount pages) gets the old figure replaced by the new one.

Usage: python scripts/verify_update.py [db]   (idempotent)
"""
import datetime as dt
import json
import pathlib
import re
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DB = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "db" / "fikarta.db")
TODAY = dt.date.today().isoformat()
c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
c.execute("""CREATE TABLE IF NOT EXISTS data_verification(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tbl TEXT NOT NULL, row_key TEXT NOT NULL, field TEXT NOT NULL,
  old_value TEXT, new_value TEXT, status TEXT NOT NULL, source_url TEXT, checked_on TEXT NOT NULL,
  UNIQUE(tbl, row_key, field))""")
offers = [o for o in json.loads((ROOT / "server" / "data" / "lender_offers.json").read_text(encoding="utf-8")) if o["product"] == "personal_loan"]


def log(tbl, key, field, old, new, status, src=None):
    c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on) VALUES(?,?,?,?,?,?,?,?)
                 ON CONFLICT(tbl,row_key,field) DO UPDATE SET old_value=COALESCE(data_verification.old_value, excluded.old_value),
                 new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url, checked_on=excluded.checked_on""",
              (tbl, key, field, None if old is None else str(old), None if new is None else str(new), status, src, TODAY))


def inr(n):
    s = str(int(n))
    if len(s) <= 3:
        return "₹" + s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join(([head] if head else []) + parts + [tail])


def fmt_rate(x):
    return f"{x:g}%"


def verified_for(name):
    n = (name or "").lower().replace("finserv", "finance")
    for o in offers:
        k = o["lender"].lower().split(" (")[0]
        if k == n.split(" (")[0] or k in n or n.split(" (")[0] in k:
            return o
    return None


stats = {"updated": 0, "confirmed": 0, "pending": 0}
old_terms = {}  # slug -> (old rate_range, old amount_range) for prose replacement

# ---------------------------------------------------------------- lenders
for r in c.execute("SELECT * FROM lenders").fetchall():
    o = verified_for(r["name"])
    key = r["slug"]
    if not o or not o.get("rate_min"):
        for f in ("rate_range", "amount_range", "fee_range", "min_cibil"):
            log("lenders", key, f, r[f], r[f], "pending")
            stats["pending"] += 1
        continue
    src = o["source_url"]
    new = {}
    new["min_rate"] = o["rate_min"]
    if o.get("rate_max"):
        new["max_rate"] = o["rate_max"]
        new["rate_range"] = f"{fmt_rate(o['rate_min'])} – {fmt_rate(o['rate_max'])}"
    if o.get("amount_min") and o.get("amount_max"):
        new["amount_range"] = f"{inr(o['amount_min'])} to {inr(o['amount_max'])}"
        new["min_loan_num"], new["max_loan_num"] = o["amount_min"], o["amount_max"]
    if o.get("fee"):
        new["fee_range"] = o["fee"]
    if o.get("min_score"):
        new["min_cibil"], new["min_cibil_num"] = f"{o['min_score']}+", o["min_score"]
    old_terms[key] = (r["rate_range"], r["amount_range"])
    for f, v in new.items():
        if f in ("min_loan_num", "max_loan_num", "min_cibil_num", "max_rate"):
            c.execute(f"UPDATE lenders SET {f}=? WHERE id=?", (v, r["id"]))
            continue
        cur = r[f]
        same = (str(cur).replace(" ", "") == str(v).replace(" ", "")) or (f == "min_rate" and cur is not None and abs(float(cur) - float(v)) < 1e-9)
        if same:
            log("lenders", key, f, cur, v, "confirmed", src)
            stats["confirmed"] += 1
        else:
            c.execute(f"UPDATE lenders SET {f}=? WHERE id=?", (v, r["id"]))
            log("lenders", key, f, cur, v, "updated", src)
            stats["updated"] += 1
    for f in ("rate_range", "amount_range", "fee_range", "min_cibil"):
        if f not in new:
            log("lenders", key, f, r[f], r[f], "pending")
            stats["pending"] += 1

L = {r["slug"]: dict(r) for r in c.execute("SELECT * FROM lenders")}

# ---------------------------------------------------------------- calculators for verified lenders
for r in c.execute("SELECT id, slug, name, min_rate, max_rate, default_rate FROM calculators WHERE calc_type='institution'").fetchall():
    o = verified_for(r["name"])
    if not o or not o.get("rate_min"):
        continue
    lo, hi = o["rate_min"], (o.get("rate_max") or r["max_rate"])
    if (r["min_rate"], r["max_rate"]) != (lo, hi):
        c.execute("UPDATE calculators SET min_rate=?, max_rate=?, default_rate=? WHERE id=?", (lo, hi, lo, r["id"]))
        log("calculators", r["slug"], "rate_range", f"{r['min_rate']}-{r['max_rate']}", f"{lo}-{hi}", "updated", o["source_url"])
        stats["updated"] += 1
    else:
        log("calculators", r["slug"], "rate_range", f"{lo}-{hi}", f"{lo}-{hi}", "confirmed", o["source_url"])
        stats["confirmed"] += 1


def emi(p, rate, n=36):
    m = rate / 1200
    return round(p * m * (1 + m) ** n / ((1 + m) ** n - 1))


# ---------------------------------------------------------------- amount pages: lender rate/EMI/fee inside each page
for r in c.execute("SELECT id, slug, amount_num, top_lenders_json, lowest_rate FROM loan_amounts").fetchall():
    try:
        items = json.loads(r["top_lenders_json"] or "[]")
    except Exception:
        continue
    changed = False
    for it in items:
        lv = L.get(it.get("slug"))
        if not lv or lv["slug"] not in old_terms:
            continue
        if it.get("rate") != lv["rate_range"]:
            it["rate"] = lv["rate_range"]
            changed = True
        if r["amount_num"] and lv["min_rate"]:
            e = emi(r["amount_num"], lv["min_rate"])
            if it.get("emi") != e:
                it["emi"], changed = e, True
        if lv["fee_range"] and it.get("proc_fee") != lv["fee_range"]:
            it["proc_fee"], changed = lv["fee_range"], True
    if changed:
        rates = [L[i["slug"]]["min_rate"] for i in items if i.get("slug") in L and L[i["slug"]]["min_rate"]]
        c.execute("UPDATE loan_amounts SET top_lenders_json=?, lowest_rate=COALESCE(?, lowest_rate) WHERE id=?",
                  (json.dumps(items, ensure_ascii=False), min(rates) if rates else None, r["id"]))
        log("loan_amounts", r["slug"], "lender_terms", None, "lender rates/EMIs/fees from official pages", "updated", "lender_offers.json")
        stats["updated"] += 1

# ---------------------------------------------------------------- salary pages
for r in c.execute("SELECT id, slug, eligible_lenders_json FROM salaries").fetchall():
    try:
        items = json.loads(r["eligible_lenders_json"] or "[]")
    except Exception:
        continue
    changed = False
    for it in items:
        lv = L.get(it.get("slug"))
        if not lv or lv["slug"] not in old_terms:
            continue
        for f, v in (("rate", lv["rate_range"].replace(" – ", "–")), ("minRate", lv["min_rate"]), ("maxLoan", lv["amount_range"].split(" to ")[-1])):
            if v and it.get(f) != v:
                it[f], changed = v, True
    if changed:
        c.execute("UPDATE salaries SET eligible_lenders_json=? WHERE id=?", (json.dumps(items, ensure_ascii=False), r["id"]))
        log("salaries", r["slug"], "lender_terms", None, "lender rates/amounts from official pages", "updated", "lender_offers.json")
        stats["updated"] += 1


# ---------------------------------------------------------------- prose: replace each lender's old figures with the new
def variants(rr):
    """'9.99% – 24%' also appears as '9.99%–24%' or '9.99% - 24%' in prose."""
    if not rr:
        return []
    a = re.split(r"\s*[–-]\s*", rr)
    if len(a) != 2:
        return [rr]
    return [f"{a[0]} – {a[1]}", f"{a[0]}–{a[1]}", f"{a[0]} - {a[1]}", f"{a[0]}-{a[1]}"]


for tbl, cols in (("comparisons", ("verdict", "paragraphs_json", "faqs_json")),):
    for r in c.execute(f"SELECT * FROM {tbl}").fetchall():
        upd = {}
        for col in cols:
            text = r[col] or ""
            new_text = text
            for slug in (r["lender_a_slug"], r["lender_b_slug"]):
                lv = L.get(slug)
                if not lv or slug not in old_terms:
                    continue
                old_rr, old_amt = old_terms[slug]
                if old_rr and lv["rate_range"] and old_rr != lv["rate_range"]:
                    for v in variants(old_rr):
                        new_text = new_text.replace(f"{lv['name']} ({v}", f"{lv['name']} ({lv['rate_range']}")
                        new_text = new_text.replace(f"{lv['name']} offers personal loans at {v}", f"{lv['name']} offers personal loans at {lv['rate_range']}")
                        new_text = new_text.replace(f"{lv['name']} offers {v}", f"{lv['name']} offers {lv['rate_range']}")
            if new_text != text:
                upd[col] = new_text
        for col, v in upd.items():
            c.execute(f"UPDATE {tbl} SET {col}=? WHERE id=?", (v, r["id"]))
        if upd:
            log(tbl, r["slug"], "lender_rates_in_text", None, "rates quoted in text updated from official pages", "updated", "lender_offers.json")
            stats["updated"] += 1

# ---------------------------------------------------------------- comparison verdicts: the "who has the lower rate" claim is
# recalculated from the updated rates; the rest of the verdict (CIBIL / salary guidance) is kept as written
for r in c.execute("SELECT id, slug, lender_a_slug, lender_b_slug, verdict FROM comparisons").fetchall():
    a, b = L.get(r["lender_a_slug"]), L.get(r["lender_b_slug"])
    v = r["verdict"] or ""
    if not a or not b or not a["min_rate"] or not b["min_rate"] or "lower starting interest rate" not in v:
        continue
    lo, hi = (a, b) if a["min_rate"] < b["min_rate"] else (b, a)
    claimed = re.match(r"\s*(.+?) leads on", v)
    if claimed and claimed.group(1).strip() == lo["name"]:
        continue  # still true
    tail = v[v.find("Choose based"):] if "Choose based" in v else ""
    if a["min_rate"] == b["min_rate"]:
        head = f"{a['name']} and {b['name']} publish the same starting rate ({fmt_rate(a['min_rate'])})."
    else:
        head = f"{lo['name']} publishes the lower starting interest rate ({fmt_rate(lo['min_rate'])} vs {fmt_rate(hi['min_rate'])})."
    nv = (head + " " + tail).strip()
    if nv == v:
        continue  # already correct
    c.execute("UPDATE comparisons SET verdict=? WHERE id=?", (nv, r["id"]))
    log("comparisons", r["slug"], "verdict", v, nv, "updated", "lender_offers.json")
    stats["updated"] += 1

# ---------------------------------------------------------------- city pages: rates and amounts from the city's own lenders
# Lenders do not price personal loans by city, so a city's "lowest rate" is the lowest published rate among the lenders listed
# for that city, and its "maximum amount" the highest published maximum among them.
for r in c.execute("SELECT id, slug, lowest_rate, max_amount, city_lenders_json FROM cities").fetchall():
    try:
        slugs = json.loads(r["city_lenders_json"] or "[]")
    except Exception:
        slugs = []
    lv = [L[s] for s in slugs if s in L and s in old_terms]
    rates = [x["min_rate"] for x in lv if x.get("min_rate")]
    maxes = [x["max_loan_num"] for x in lv if x.get("max_loan_num")]
    if rates:
        best = min(rates)
        if r["lowest_rate"] is None or abs(float(r["lowest_rate"]) - best) > 1e-9:
            c.execute("UPDATE cities SET lowest_rate=? WHERE id=?", (best, r["id"]))
            log("cities", r["slug"], "lowest_rate", r["lowest_rate"], best, "updated", "lender_offers.json (city's lenders)")
            stats["updated"] += 1
        else:
            log("cities", r["slug"], "lowest_rate", best, best, "confirmed", "lender_offers.json (city's lenders)")
            stats["confirmed"] += 1
    if maxes:
        m = inr(max(maxes))
        if r["max_amount"] != m:
            c.execute("UPDATE cities SET max_amount=? WHERE id=?", (m, r["id"]))
            log("cities", r["slug"], "max_amount", r["max_amount"], m, "updated", "lender_offers.json (city's lenders)")
            stats["updated"] += 1
        else:
            log("cities", r["slug"], "max_amount", m, m, "confirmed", "lender_offers.json (city's lenders)")
            stats["confirmed"] += 1

# ---------------------------------------------------------------- everything else is kept and queued for verification
for tbl, fields in (("nbfcs", ("max_loan", "min_cibil", "fee_range", "disbursal_speed")), ("loan_apps", ("min_amount", "tenure_range")),
                    ("loan_amounts", ("min_salary", "min_cibil")), ("cities", ("disbursal",)), ("calculators", ("processing_fee", "official_url", "cor_number"))):
    n = c.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
    for f in fields:
        log(tbl, "*", f, None, None, "pending", None)
    stats["pending"] += n * len(fields)
c.commit()
print(stats)
print("ledger rows:", c.execute("SELECT status, COUNT(*) FROM data_verification GROUP BY status").fetchall())
