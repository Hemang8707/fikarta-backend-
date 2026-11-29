"""Verify loan apps against RBI's "DLAs deployed by Regulated Entities" directory and update in place (nothing deleted).

Source: https://data.rbi.org.in (Citizen's Corner > DLA's deployed by Regulated Entities), exported to Excel or JSON.
For each app found in the directory: rbi_records_json (every regulated entity that reported it, its lending service
provider, entity website, grievance officer and contact), nbfc_partners_json, grievance_officer/contact, status_verdict
and directory_checked_date are set from RBI. Apps not in the directory get status "Not found in RBI's DLA directory".
Ratings, downloads, amounts and APRs are not in RBI's directory: kept and logged as 'unverifiable'.

Usage: python scripts/verify_loan_apps.py <rbi_dla.xlsx|.json> [db]
"""
import datetime as dt
import json
import re
import sqlite3
import sys

SRC_FILE = sys.argv[1]
DB = sys.argv[2] if len(sys.argv) > 2 else "db/fikarta.db"
TODAY = dt.date.today()
SRC = "https://data.rbi.org.in/BOE/OpenDocument/opendoc/custom.jsp?sIDType=CUID&iDocID=ARfEgy.WNSVIvFfvSIVmBCw"


def load():
    if SRC_FILE.lower().endswith(".json"):
        return json.load(open(SRC_FILE, encoding="utf-8"))
    import openpyxl
    ws = openpyxl.load_workbook(SRC_FILE, read_only=True).worksheets[0]
    rows = [r for r in ws.iter_rows(values_only=True) if any(r)]
    hi, off = next((i, j) for i, r in enumerate(rows) for j, v in enumerate(r) if v and str(v).strip().lower().startswith("sr"))
    out, entity = [], None
    for r in rows[hi + 1:]:
        cells = [None if v is None else str(v).strip() for v in r[off:]]
        if not cells or cells[0] is None:
            continue
        # merged "Entity Name" cells: on continuation rows the entity cell is empty (or missing, starting at the website)
        if len(cells) > 1 and cells[1] and not cells[1].lower().startswith(("http", "www")):
            entity = cells[1]
            rest = cells[2:]
        elif len(cells) > 1 and cells[1] is None:
            rest = cells[2:]
        else:
            rest = cells[1:]
        rest = (rest + [None] * 9)[:9]
        site, etype, dla, owner, platform, link, officer, email, phone = rest
        phone = re.sub(r"\.0$", "", phone or "") or None
        out.append({"entity": entity, "website": site, "type": etype, "dla": dla, "owner": owner, "platform": platform,
                    "link": (link or "").strip(" ?"), "officer": officer, "email": email, "phone": phone})
    return out


CORP = r"\b(limited|ltd|private|pvt|finserv|financial services|finance|india|technologies|website|web|online|services)\b"


def norm(s):
    s = (s or "").lower().strip()
    s = re.sub(r"^(app store|play store|google play|android|ios|website)\s*:\s*", "", s)  # "App Store: Axis Mobile: ..."
    s = re.sub(r"[:\-–|(].*$", "", s)  # "Rupee112: Personal Loan App" -> "rupee112"
    s = re.sub(r"\b(personal loan|instant loan|loan app|app|loans?)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def norm_loose(s):
    return norm(re.sub(CORP, " ", (s or "").lower()))


def ent_key(s):
    s = re.sub(r"\(.*?\)", " ", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"\b(limited|ltd|private|pvt|company|co)\b", " ", s))


rows = [r for r in load() if r.get("dla")]
by, by_loose, by_entity = {}, {}, {}
for r in rows:
    by.setdefault(norm(r["dla"]), []).append(r)
    by_loose.setdefault(norm_loose(r["dla"]), []).append(r)
    by_entity.setdefault(ent_key(r["entity"]), []).append(r)
ALIAS = {"sbi": "statebankofindia", "state bank": "statebankofindia", "bob": "bankofbaroda", "boi": "bankofindia",
         "bom": "bankofmaharashtra", "iob": "indianoverseasbank", "cbi": "centralbankofindia", "pnb": "punjabnationalbank",
         "canara": "canarabank", "union bank": "unionbankofindia", "central bank": "centralbankofindia", "punjab sind bank": "punjabsindbank",
         "chola finance": "cholamandaleminvestmentandfinance", "cholamandalam": "cholamandaleminvestmentandfinance",
         "hdb financial": "hdbfinancialservices", "fullerton india": "smfgindiacredit",
         "chola finance": "cholamandalaminvestmentandfinance", "cholamandalam": "cholamandalaminvestmentandfinance",
         "iob": "indianoverseasbank", "ubi": "unionbankofindia", "punjab sind bank": "punjabandsindbank", "axis": "axisbank",
         "kotak": "kotakmahindrabank", "kotak bank": "kotakmahindrabank", "idfc bank": "idfcfirstbank", "ratnakar bank": "rblbank",
         "sib": "southindianbank", "kvb": "karurvysyabank", "kbl": "karnatakabank", "cub": "cityunionbank", "j&k bank": "jammukashmirbank",
         "jk bank": "jammukashmirbank", "catholic syrian bank": "csbbank", "au bank": "ausmallfinancebank", "au sfb": "ausmallfinancebank",
         "equitas sfb": "equitassmallfinancebank", "equitas bank": "equitassmallfinancebank", "ujjivan bank": "ujjivansmallfinancebank",
         "ujjivan sfb": "ujjivansmallfinancebank", "shriram transport": "shriramfinance", "indiabulls housing": "sammaancapital"}


def entity_rows(name):
    """A lender brand ('Axis Bank', 'SBI'): the apps that regulated entity itself reported to RBI."""
    k = ALIAS.get((name or "").lower().strip(), ent_key(name))
    if not k or len(k) < 3:
        return []
    exact = by_entity.get(k)
    if exact:
        return exact
    cands = [v for ek, v in by_entity.items() if ek.startswith(k) or (len(k) >= 6 and k in ek)]
    return cands[0] if len(cands) == 1 else []

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
c.execute("""CREATE TABLE IF NOT EXISTS data_verification(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tbl TEXT NOT NULL, row_key TEXT NOT NULL, field TEXT NOT NULL,
  old_value TEXT, new_value TEXT, status TEXT NOT NULL, source_url TEXT, checked_on TEXT NOT NULL, UNIQUE(tbl, row_key, field))""")


def log(key, field, old, new, status):
    c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on) VALUES('loan_apps',?,?,?,?,?,?,?)
                 ON CONFLICT(tbl,row_key,field) DO UPDATE SET new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url,
                 checked_on=excluded.checked_on""", (key, field, None if old is None else str(old)[:500], None if new is None else str(new)[:500], status, SRC, TODAY.isoformat()))


checked = TODAY.strftime("%d %B %Y").lstrip("0")
stats = {"listed": 0, "not_listed": 0, "fields_updated": 0, "fields_confirmed": 0}
for a in c.execute("SELECT * FROM loan_apps").fetchall():
    hits = by.get(norm(a["name"])) or by_loose.get(norm_loose(a["name"])) or []
    as_entity = False
    if not hits:
        hits = entity_rows(a["name"])
        as_entity = bool(hits)
    if not hits:
        new = {"status_verdict": "Not found in RBI's DLA directory", "directory_checked_date": checked}
        stats["not_listed"] += 1
    else:
        stats["listed"] += 1
        recs, seen = [], set()
        for h in hits:
            k = (h["entity"], h["owner"])
            if k in seen:
                continue
            seen.add(k)
            owner = h["owner"] or ""
            recs.append({"regulated_entity": h["entity"], "entity_type": h["type"],
                         "lsp": "None: the app is self-owned by the regulated entity" if owner.lower().startswith("self") else owner,
                         "entity_website": h["website"], "grievance_officer": h["officer"],
                         "grievance_contact": ", ".join(x for x in (h["email"], h["phone"]) if x),
                         "platforms": sorted({x["platform"] for x in hits if x["entity"] == h["entity"] and x["platform"]})})
        entities = sorted({r["regulated_entity"] for r in recs if r["regulated_entity"]})
        new = {"rbi_records_json": json.dumps(recs, ensure_ascii=False), "nbfc_partners_json": json.dumps(entities, ensure_ascii=False),
               "grievance_officer": recs[0]["grievance_officer"], "grievance_contact": recs[0]["grievance_contact"],
               "status_verdict": (f"Regulated entity in RBI's DLA directory with {len({h['dla'] for h in hits})} listed app(s): "
                                  + ", ".join(sorted({h['dla'] for h in hits})[:4]))[:240] if as_entity else
                                 "Listed in RBI's DLA directory" + (f" (reported by {len(entities)} regulated entities)" if len(entities) > 1 else ""),
               "directory_checked_date": checked}
    for f, v in new.items():
        if v in (None, ""):
            continue
        if str(a[f] or "") == str(v):
            log(a["slug"], f, a[f], v, "confirmed")
            stats["fields_confirmed"] += 1
        else:
            c.execute(f"UPDATE loan_apps SET {f}=? WHERE id=?", (v, a["id"]))
            log(a["slug"], f, a[f], v, "updated")
            stats["fields_updated"] += 1
    for f in ("rating", "downloads", "min_amount", "max_amount", "apr_range", "tenure_range"):
        if a[f]:
            log(a["slug"], f, a[f], a[f], "unverifiable")  # not in RBI's directory
c.commit()
print(stats, "| RBI directory rows:", len(rows), "| distinct apps:", len(by))
