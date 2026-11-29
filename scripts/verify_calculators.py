"""Verify lender EMI calculators against RBI sources and update in place.

  * official_url: the lender's website as reported to RBI (DLA directory "Website of RE"), or the lender's own site from
    the verified offers table. A link to a domain that does not exist is wrong data and is cleared (logged).
  * gro_email: the email RBI's NBFC registry lists for that company (nbfcs.rbi_registered_email, already verified).
  * cor_number: RBI's corporate identification number for the company from the registry (nbfcs.cin).
  * min/max rate: from the verified offers table where the lender publishes it (done by verify_update.py); otherwise kept
    and logged 'unverifiable' (the lender does not publish a rate).

Usage: python scripts/verify_calculators.py <rbi_dla.json> [db] [--dns]
"""
import datetime as dt
import json
import pathlib
import re
import socket
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DLA = sys.argv[1]
DB = next((a for a in sys.argv[2:] if not a.startswith("--")), str(ROOT / "db" / "fikarta.db"))
DNS = "--dns" in sys.argv
TODAY = dt.date.today().isoformat()


def key(s):
    s = re.sub(r"\(.*?\)", " ", (s or "").lower())
    s = re.sub(r"\b(limited|ltd|private|pvt|company|co|the)\b\.?", " ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def site(u):
    u = (u or "").strip().split("http")[-1]
    u = re.sub(r"^s?://", "", u).strip("/ ")
    host = u.split("/")[0].lower()
    return ("https://" + host) if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host) else None


dla = json.load(open(DLA, encoding="utf-8"))
web_by_entity = {}
for r in dla:
    s = site(r.get("website"))
    if s and r.get("entity"):
        web_by_entity.setdefault(key(r["entity"]), s)
offers = json.loads((ROOT / "server" / "data" / "lender_offers.json").read_text(encoding="utf-8"))
web_by_lender = {key(o["lender"]): "https://" + o["domain"].removeprefix("www.") for o in offers if o.get("domain")}

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
nb = {}
for r in c.execute("SELECT name, legal_name, cin, rbi_registered_email, cor_status FROM nbfcs"):
    for n in (r["name"], r["legal_name"]):
        if n:
            nb.setdefault(key(n), r)
dns_cache = {}
FREE_MAIL = ("gmail.", "yahoo.", "hotmail.", "outlook.", "rediffmail.", "live.", "ymail.", "icloud.", "aol.", "protonmail.", "zoho.")


def _email_site(email):
    """The company's own domain from the email RBI lists (not for free mail providers)."""
    m = re.search(r"@([a-z0-9.-]+\.[a-z]{2,})", (email or "").lower())
    if not m or m.group(1).startswith(FREE_MAIL):
        return None
    return "https://" + m.group(1).removeprefix("mail.")


def resolves(url):
    h = url.split("//")[-1].split("/")[0]
    if h not in dns_cache:
        try:
            socket.setdefaulttimeout(4)
            socket.gethostbyname(h)
            dns_cache[h] = True
        except Exception:
            dns_cache[h] = False
    return dns_cache[h]


def log(k, f, old, new, status, src):
    c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on) VALUES('calculators',?,?,?,?,?,?,?)
                 ON CONFLICT(tbl,row_key,field) DO UPDATE SET new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url,
                 checked_on=excluded.checked_on""", (k, f, None if old is None else str(old), None if new is None else str(new), status, src, TODAY))


stats = {"url_updated": 0, "url_confirmed": 0, "url_cleared": 0, "url_unchecked": 0, "email_updated": 0, "cin_updated": 0}
for r in c.execute("SELECT id, slug, name, official_url, gro_email, cor_number FROM calculators WHERE calc_type='institution'").fetchall():
    k = key(r["name"])
    k2 = key((r["name"] or "").replace("Finserv", "Finance"))
    real = web_by_lender.get(k) or web_by_lender.get(k2) or web_by_entity.get(k) or web_by_entity.get(k2)
    if re.search(r"\bbank\b", r["name"] or "", re.I) and r["cor_number"] in (None, "RBI-CoR Verified"):
        # banks hold a banking licence, not an NBFC Certificate of Registration
        c.execute("UPDATE calculators SET cor_number=? WHERE id=?", ("Bank licensed by RBI", r["id"]))
        log(r["slug"], "cor_number", r["cor_number"], "Bank licensed by RBI", "updated", "https://www.rbi.org.in/commonperson/English/Scripts/BanksInIndia.aspx")
    elif r["cor_number"] == "RBI-CoR Verified" and nb.get(k) is not None and not nb[k]["cin"]:
        c.execute("UPDATE calculators SET cor_number=? WHERE id=?", (nb[k]["cor_status"], r["id"]))
        log(r["slug"], "cor_number", r["cor_number"], nb[k]["cor_status"], "updated", "RBI NBFC registry (status)")
    src = "lender_offers.json" if web_by_lender.get(k) else "RBI DLA directory (Website of RE)"
    cur = r["official_url"]
    if real:
        if (cur or "").rstrip("/").lower().replace("www.", "") == real.lower().replace("www.", ""):
            stats["url_confirmed"] += 1
            log(r["slug"], "official_url", cur, real, "confirmed", src)
        else:
            c.execute("UPDATE calculators SET official_url=? WHERE id=?", (real, r["id"]))
            stats["url_updated"] += 1
            log(r["slug"], "official_url", cur, real, "updated", src)
    elif cur and nb.get(k) is not None and _email_site(nb[k]["rbi_registered_email"]):
        mail_site = _email_site(nb[k]["rbi_registered_email"])
        if cur.rstrip("/").lower().replace("www.", "") == mail_site:
            stats["url_confirmed"] += 1
            log(r["slug"], "official_url", cur, cur, "confirmed", "RBI NBFC registry (email domain)")
        else:
            c.execute("UPDATE calculators SET official_url=? WHERE id=?", (mail_site, r["id"]))
            stats["url_updated"] += 1
            log(r["slug"], "official_url", cur, mail_site, "updated", "RBI NBFC registry (company email domain)")
    elif cur and DNS and not resolves(cur):
        c.execute("UPDATE calculators SET official_url=NULL WHERE id=?", (r["id"],))
        stats["url_cleared"] += 1
        log(r["slug"], "official_url", cur, None, "updated", "domain does not exist (DNS)")
    elif cur:
        stats["url_unchecked"] += 1
        log(r["slug"], "official_url", cur, cur, "pending", None)
    n = nb.get(k)
    if n is not None:
        if n["rbi_registered_email"] and (r["gro_email"] or "").lower() != n["rbi_registered_email"].lower():
            c.execute("UPDATE calculators SET gro_email=? WHERE id=?", (n["rbi_registered_email"], r["id"]))
            stats["email_updated"] += 1
            log(r["slug"], "gro_email", r["gro_email"], n["rbi_registered_email"], "updated", "RBI NBFC registry")
        if n["cin"] and r["cor_number"] != n["cin"]:
            c.execute("UPDATE calculators SET cor_number=? WHERE id=?", (n["cin"], r["id"]))
            stats["cin_updated"] += 1
            log(r["slug"], "cor_number", r["cor_number"], n["cin"], "updated", "RBI NBFC registry (CIN)")
c.commit()
print(stats)
