"""Correct lender identity data on EMI calculators, in place, with every change logged in data_verification.

  * Lender calculators (Bajaj Finserv, Navi, CASHe, ...): RBI-registered entity's CIN and RBI email, the lender's own
    site and published personal-loan terms (lender_offers.json).
  * Bank product calculators (SBI Home Loan, HDFC Car Loan, ...): "Bank licensed by RBI", the bank's site and the bank's
    published rate for that product when we have it.
  * Generic calculators (Wedding, 5 Lakh, APR...): these are not lenders, so a "RBI-CoR Verified" badge or a link such as
    https://wedding.com is wrong; both are cleared (the old value stays in the ledger).
  * Bank names that lost the word "Bank" during an earlier import ("Axis Limited") are restored from the bank's site.

Usage: python scripts/fix_calculators_lenders.py [db] [--apply]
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
offers = json.loads((ROOT / "server" / "data" / "lender_offers.json").read_text(encoding="utf-8"))

# calculator name -> (offers lender, RBI registry name pattern, site)
LENDERS = {
    "Bajaj Finserv": ("Bajaj Finance", "bajaj finance ltd", "https://www.bajajfinserv.in"),
    "MoneyView": ("Moneyview", "whizdm finance", "https://moneyview.in"),
    "KreditBee": ("KreditBee", "krazybee services", "https://www.kreditbee.in"),
    "Navi": ("Navi", "navi finserv", "https://navi.com"),
    "Fullerton India (now SMFG India Credit)": ("SMFG India Credit", "smfg india credit", "https://www.smfgindiacredit.com"),
    "Fibe (EarlySalary)": ("Fibe", "earlysalary services", "https://www.fibe.in"),
    "Home Credit": ("Home Credit India", "home credit india finance", "https://www.homecredit.co.in"),
    "CASHe": ("CASHe", "bhanix finance", "https://www.cashe.co.in"),
}
BANKS = {"sbi": ("State Bank of India", "https://sbi.bank.in"), "hdfc": ("HDFC Bank", "https://www.hdfc.bank.in"),
         "icici": ("ICICI Bank", "https://www.icicibank.com"), "axis": ("Axis Bank", "https://www.axis.bank.in"),
         "kotak mahindra": ("Kotak Mahindra Bank", "https://www.kotak.bank.in")}
PRODUCT_WORDS = {"home loan": "home_loan", "car loan": "car_loan", "personal loan": "personal_loan"}

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
changes = []


def offer(lender, product):
    return next((o for o in offers if o["lender"] == lender and o["product"] == product), None)


def setf(r, field, new, src):
    old = r[field]
    if (old if old is not None else None) == new:
        status = "confirmed"
    else:
        status = "updated"
        changes.append((r["name"], field, old, new))
        if APPLY:
            c.execute(f"UPDATE calculators SET {field}=? WHERE id=?", (new, r["id"]))
    if APPLY:
        c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on)
                     VALUES('calculators',?,?,?,?,?,?,?) ON CONFLICT(tbl,row_key,field) DO UPDATE SET old_value=COALESCE(data_verification.old_value, excluded.old_value),
                     new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url, checked_on=excluded.checked_on""",
                  (r["slug"], field, None if old is None else str(old), None if new is None else str(new), status, src, TODAY))


def rates_from(r, o):
    if not o:
        return
    src = o["source_url"]
    if o.get("rate_min") is not None:
        setf(r, "min_rate", o["rate_min"], src)
    if o.get("rate_max") is not None:
        setf(r, "max_rate", o["rate_max"], src)
    if o.get("fee"):
        setf(r, "processing_fee", o["fee"], src)


def nkey(s):
    s = re.sub(r"\(.*?\)|\b(formerly|earlier|old name|now)\b.*$", " ", (s or "").lower())
    s = re.sub(r"\b(limited|ltd|private|pvt|the|india)\b\.?", " ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


BY_KEY = {nkey(o["lender"]): o for o in offers if o["product"] == "personal_loan"}
rows = c.execute("SELECT * FROM calculators WHERE calc_type='institution'").fetchall()
for r in rows:
    name = r["name"] or ""
    if name in LENDERS:
        lender, pat, url = LENDERS[name]
        n = c.execute("SELECT cin, rbi_registered_email FROM nbfcs WHERE lower(name) LIKE ? LIMIT 1", ("%" + pat + "%",)).fetchone()
        if n and n["cin"]:
            setf(r, "cor_number", n["cin"], "RBI NBFC registry (CIN)")
        if n and n["rbi_registered_email"]:
            setf(r, "gro_email", n["rbi_registered_email"], "RBI NBFC registry")
        setf(r, "official_url", url, "lender_offers.json (lender's own site)")
        rates_from(r, offer(lender, "personal_loan"))
        continue
    low = name.lower()
    bank = next((v for k, v in BANKS.items() if low.startswith(k + " ")), None)
    prod = next((v for k, v in PRODUCT_WORDS.items() if k in low), None)
    if name == "Bajaj Finserv Home Loan":
        setf(r, "cor_number", "Housing finance company regulated by RBI", "https://www.bajajhousingfinance.in")
        setf(r, "official_url", "https://www.bajajhousingfinance.in", "lender_offers.json")
        rates_from(r, offer("Bajaj Housing Finance", "home_loan"))
        continue
    if bank and prod:
        setf(r, "cor_number", "Bank licensed by RBI", "https://www.rbi.org.in/commonperson/English/Scripts/BanksInIndia.aspx")
        setf(r, "official_url", bank[1], "lender_offers.json (bank's own site)")
        rates_from(r, offer(bank[0], prod))
        continue
    if r["cor_number"] == "RBI-CoR Verified":
        # not a lender: a purpose / amount / concept calculator
        setf(r, "cor_number", None, "not a lender (generic calculator)")
        u = r["official_url"] or ""
        stem = re.sub(r"\.(com|in|co\.in)$", "", re.sub(r"^https?://(www\.)?", "", u).split("/")[0]).replace("-", "")
        if u and stem == r["slug"].replace("-", ""):
            setf(r, "official_url", None, "not a lender (link was made from the calculator name)")
        continue
    # a bank whose name lost "Bank" in an import: 'Axis Limited' with site axisbank / axis.bank.in
    m = re.fullmatch(r"(.+?) Limited", name)
    if m and re.search(r"bank", r["official_url"] or "", re.I) and "bank" not in low:
        name = f"{m.group(1)} Bank Limited"
        setf(r, "name", name, "official site domain " + r["official_url"])
    # a registered lender we hold verified personal-loan terms for ('Axis Bank Limited' -> 'Axis Bank')
    o = BY_KEY.get(nkey(name))
    if o:
        rates_from(r, o)


def _fix_caps(s):
    for w, rep in (("Sbi", "SBI"), ("Hdfc", "HDFC"), ("Icici", "ICICI"), ("Apr", "APR"), ("Cibil", "CIBIL"), ("Itr", "ITR"), ("Emi", "EMI"),
                   ("Hsbc", "HSBC"), ("Dbs", "DBS"), ("Idbi", "IDBI"), ("Rbl", "RBL"), ("Iifl", "IIFL"), ("Au Small", "AU Small"),
                   ("L T Finance", "L&T Finance"), ("Bank Of", "Bank of"), ("State Bank Of", "State Bank of")):
        s = re.sub(rf"\b{w}\b", rep, s)
    return s


for r in c.execute("SELECT * FROM calculators").fetchall():
    if r["name"] and _fix_caps(r["name"]) != r["name"]:
        setf(r, "name", _fix_caps(r["name"]), "spelling of the lender / term")
if APPLY:
    c.commit()
for ch in changes:
    print(ch)
print(("APPLIED " if APPLY else "DRY RUN ") + str(len(changes)) + " changes")
