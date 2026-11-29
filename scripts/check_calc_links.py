"""Check the calculator 'official site' links that no registry could confirm, by fetching each page.

A link is confirmed when the page (or the address it redirects to) names the lender: a distinctive word of the lender's
name appears in the final host name, the page title or the page text. Results go to the data_verification ledger:
  confirmed  - the page names the lender
  mismatch   - the page loads but does not name the lender (the website export hides such links)
  dead       - the domain does not resolve or the page is a parked / for-sale domain (link cleared, old value logged)
  unreachable- timeouts and HTTP errors (left as they are, still pending)

Usage: python scripts/check_calc_links.py [db] [--apply]
"""
import concurrent.futures as cf
import datetime as dt
import re
import socket
import sqlite3
import sys

import requests

DB = next((a for a in sys.argv[1:] if not a.startswith("--")), "db/fikarta.db")
APPLY = "--apply" in sys.argv
TODAY = dt.date.today().isoformat()
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
GENERIC = set("""limited ltd private pvt company finance financial finances fin finserv finvest fincorp fincap capital credit credits
bank banking services service investment investments invest leasing lease india indian holdings holding formerly known earlier
name changed old the and of co corporation corp securities trading traders enterprises consultants credits loans loan money
general hire purchase industries global ventures infra growth development""".split())
PARKED = re.compile(r"domain (is )?for sale|buy this domain|parked free|this domain may be for sale|hugedomains|sedo\.com|dan\.com", re.I)


def tokens(name):
    name = re.sub(r"\(.*?\)", " ", name or "")
    name = re.split(r"\b(formerly|earlier|old name|now known)\b", name, flags=re.I)[0]
    raw = re.findall(r"[a-z0-9]+", name.lower())
    words = [w for w in raw if w not in GENERIC and len(w) >= 3]
    out = set(words)
    run = ""
    for w in raw + [""]:  # 'A R C Finance' -> 'arc', 'S M C Credits' -> 'smc'
        if len(w) == 1:
            run += w
            continue
        if len(run) >= 2:
            out.add(run)
        run = ""
    if len(words) >= 2:
        out.add("".join(words[:2]))
        out.add("".join(w[0] for w in words))  # initials, e.g. 'agfcpl'
    return out


def check(row):
    slug, name, url = row
    host = re.sub(r"^https?://", "", url).split("/")[0]
    try:
        socket.gethostbyname(host)
    except Exception:
        return slug, url, "dead", "domain does not resolve"
    try:
        r = requests.get(url, headers=UA, timeout=15, allow_redirects=True)
    except Exception as e:
        return slug, url, "unreachable", type(e).__name__
    text = (r.text or "")[:400000]
    if PARKED.search(text[:20000]):
        return slug, url, "dead", "parked / for-sale domain"
    if r.status_code >= 400:
        return slug, url, "unreachable", f"HTTP {r.status_code}"
    final_host = re.sub(r"^https?://(www\.)?", "", r.url).split("/")[0].lower()
    if final_host in ("inb.link",) or "parking" in final_host:
        return slug, url, "dead", f"parked domain ({final_host})"
    blob = (final_host.replace(".", " ") + " " + re.sub(r"<[^>]+>", " ", text)).lower()
    squash = re.sub(r"[^a-z0-9]", "", blob)
    toks = tokens(name)
    hit = [t for t in toks if (len(t) >= 4 and t in squash) or re.search(rf"\b{re.escape(t)}\b", blob)]
    if hit:
        return slug, url, "confirmed", "page names the lender: " + ",".join(sorted(hit)[:3]) + f" ({r.url[:120]})"
    base = lambda h: ".".join(h.removeprefix("www.").split(".")[-3:]) if h.endswith((".co.in", ".org.in", ".com.cn")) else ".".join(h.removeprefix("www.").split(".")[-2:])
    if base(final_host) != base(host.lower()):
        # the lender's old domain now sends visitors to an unrelated site (expired / taken over)
        return slug, url, "dead", f"redirects to an unrelated site ({final_host})"
    return slug, url, "mismatch", f"page does not name the lender ({r.url[:120]})"


c = sqlite3.connect(DB)
rows = c.execute("""SELECT k.slug, k.name, k.official_url FROM calculators k JOIN data_verification v
                    ON v.tbl='calculators' AND v.row_key=k.slug AND v.field='official_url' AND v.status='pending'
                    WHERE k.official_url IS NOT NULL""").fetchall()
print("to check", len(rows), flush=True)
res = []
with cf.ThreadPoolExecutor(16) as ex:
    for i, x in enumerate(ex.map(check, rows)):
        res.append(x)
        if i % 100 == 0:
            print(i, x, flush=True)
counts = {}
for slug, url, st, why in res:
    counts[st] = counts.get(st, 0) + 1
    if not APPLY or st == "unreachable":
        continue
    status = {"confirmed": "confirmed", "mismatch": "mismatch", "dead": "updated"}[st]
    new = None if st == "dead" else url
    if st == "dead":
        c.execute("UPDATE calculators SET official_url=NULL WHERE slug=?", (slug,))
    c.execute("""UPDATE data_verification SET new_value=?, status=?, source_url=?, checked_on=?
                 WHERE tbl='calculators' AND row_key=? AND field='official_url'""",
              (new, status, ("page check: " + why) if st != "dead" else why, TODAY, slug))
if APPLY:
    c.commit()
print(counts)
for slug, url, st, why in res:
    if st in ("mismatch", "dead"):
        print(st, slug, url, why)
