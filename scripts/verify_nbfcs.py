"""Verify the NBFC directory against RBI's official lists and update it in place (nothing deleted).

Sources (download from https://www.rbi.org.in/Scripts/BS_NBFCList.aspx):
  * List_of_NBFCs_and_ARCs_registered_with_the_RBI.xlsx  -> name, regional office, deposit CoR, classification, CIN, layer,
    address, email
  * List_of_NBFCs_and_ARCs_whose_CoR_has_been_cancelled_by_the_RBI.xlsx -> cancelled companies

Matching: CIN first (exact), then normalised company name. Updated from RBI: cin, rbi_regional_office, classification,
address, rbi_registered_email, cor_status ('Registered with RBI' / 'CoR cancelled by RBI' / 'Not found in RBI list').
Fields RBI does not publish (loan amount, CIBIL, fees, disbursal time, rates) are kept and logged as 'unverifiable'.

Usage: python scripts/verify_nbfcs.py <registered.xlsx> <cancelled.xlsx> [db]
"""
import datetime as dt
import re
import sqlite3
import sys



REG, CAN = sys.argv[1], sys.argv[2]
DB = sys.argv[3] if len(sys.argv) > 3 else "db/fikarta.db"
TODAY = dt.date.today().isoformat()
SRC = "https://www.rbi.org.in/Scripts/BS_NBFCList.aspx"
CLASS = {"ICC": "Investment and Credit Company (NBFC-ICC)", "CIC": "Core Investment Company (NBFC-CIC)", "IFC": "Infrastructure Finance Company (NBFC-IFC)",
         "PD": "Primary Dealer", "MFI": "NBFC-Microfinance Institution (NBFC-MFI)", "IDF": "Infrastructure Debt Fund (NBFC-IDF)",
         "Factor": "NBFC-Factor", "P2P": "NBFC-Peer to Peer Lending Platform (NBFC-P2P)", "AA": "NBFC-Account Aggregator (NBFC-AA)",
         "MGC": "Mortgage Guarantee Company (NBFC-MGC)", "HFC": "Housing Finance Company (HFC)"}


def norm(s):
    s = (s or "").lower().replace("\xa0", " ")
    s = re.sub(r"\(\s*p\s*\)|\bp\.?\s+(?=ltd|limited)", " private ", s)  # "(P) Ltd", "P Ltd" -> private limited
    s = re.sub(r"\(.*?\)", " ", s)  # "(formerly ...)", "(applied for cancellation)"
    s = re.sub(r"\bpvt\b\.?", "private", s)
    s = re.sub(r"\bltd\b\.?", "limited", s)
    s = re.sub(r"\bco\b\.?", "company", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def rows(path, sheet_idx=0):
    if path.lower().endswith(".json"):  # same rows exported from the RBI workbook (for machines without openpyxl)
        import json
        return json.load(open(path, encoding="utf-8"))
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True).worksheets[sheet_idx]
    out = list(ws.iter_rows(values_only=True))
    hdr_i = next(i for i, r in enumerate(out) if r and any(str(x or "").strip().lower().startswith(("nbfc name", "name of the company")) for x in r))
    hdr = [str(x or "").strip() for x in out[hdr_i]]
    return [dict(zip(hdr, r)) for r in out[hdr_i + 1:] if r and any(r)]


reg = rows(REG)
can = rows(CAN)
col = lambda d, start: next((d[k] for k in d if k.lower().startswith(start)), None)  # noqa: E731
by_cin = {str(col(r, "corporate")).strip().upper(): r for r in reg if col(r, "corporate")}
by_name = {norm(col(r, "nbfc name")): r for r in reg}
cancelled = {norm(col(r, "name of the company")) for r in can}

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
c.execute("""CREATE TABLE IF NOT EXISTS data_verification(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tbl TEXT NOT NULL, row_key TEXT NOT NULL, field TEXT NOT NULL,
  old_value TEXT, new_value TEXT, status TEXT NOT NULL, source_url TEXT, checked_on TEXT NOT NULL, UNIQUE(tbl, row_key, field))""")


def log(key, field, old, new, status):
    c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on) VALUES('nbfcs',?,?,?,?,?,?,?)
                 ON CONFLICT(tbl,row_key,field) DO UPDATE SET new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url,
                 checked_on=excluded.checked_on""", (key, field, None if old is None else str(old), None if new is None else str(new), status, SRC, TODAY))


stats = {"matched": 0, "cancelled": 0, "not_found": 0, "fields_updated": 0, "fields_confirmed": 0}
for r in c.execute("SELECT * FROM nbfcs").fetchall():
    m = None
    if r["cin"]:
        m = by_cin.get(str(r["cin"]).strip().upper())
    if m is None:
        m = by_name.get(norm(r["name"])) or by_name.get(norm(r["legal_name"]))
    if m is None:
        mca = re.search(r"name as per mca\s*-\s*([^)]+)\)", r["name"] or "", re.I)  # official name in the MCA register
        if mca:
            m = by_name.get(norm(mca.group(1)))
    if m is None:
        if norm(r["name"]) in cancelled or norm(r["legal_name"]) in cancelled:
            status = "CoR cancelled by RBI"
        elif re.search(r"\bbank\b", r["name"] or "", re.I) or "bank" in (r["classification"] or "").lower():
            status = "Bank regulated by RBI (not an NBFC)"  # banks are licensed as banks and never appear on the NBFC list
        else:
            status = "Not found in RBI list"
        stats["cancelled" if status.startswith("CoR") else ("banks" if status.startswith("Bank") else "not_found")] = \
            stats.get("cancelled" if status.startswith("CoR") else ("banks" if status.startswith("Bank") else "not_found"), 0) + 1
        if r["cor_status"] != status:
            c.execute("UPDATE nbfcs SET cor_status=? WHERE id=?", (status, r["id"]))
            log(r["slug"], "cor_status", r["cor_status"], status, "updated")
        continue
    stats["matched"] += 1
    cls = str(col(m, "classification") or "").strip()
    new = {
        "cin": str(col(m, "corporate") or "").strip() or None,
        "rbi_regional_office": str(col(m, "regional") or "").strip() or None,
        "classification": CLASS.get(cls, cls) or None,
        "address": " ".join(str(col(m, "address") or "").split()) or None,
        "rbi_registered_email": str(col(m, "email") or "").strip() or None,
        "cor_status": "Registered with RBI" + (" (can accept deposits)" if str(col(m, "whether") or "").strip().lower() == "yes" else ""),
    }
    for f, v in new.items():
        if v is None:
            continue
        cur = r[f]
        if (cur or "").strip().lower() == v.lower():
            log(r["slug"], f, cur, v, "confirmed")
            stats["fields_confirmed"] += 1
        else:
            c.execute(f"UPDATE nbfcs SET {f}=? WHERE id=?", (v, r["id"]))
            log(r["slug"], f, cur, v, "updated")
            stats["fields_updated"] += 1
    for f in ("max_loan", "min_cibil", "fee_range", "disbursal_speed", "rate_range"):
        if r[f]:
            log(r["slug"], f, r[f], r[f], "unverifiable")  # RBI does not publish lending terms
c.commit()
print(stats)
print("RBI registered:", len(reg), "| cancelled list:", len(can))
