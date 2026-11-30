"""Repair cross-page links in the content database, in place, with each change logged in data_verification (field 'links').

  * salaries.eligible_lenders / loan_amounts.top_lenders: lender slugs written with another name ("state-bank-of-india")
    are set to the lender table's slug ("sbi"); an entry that is a loan app, not a lender, links to its loan-app page
    (kind "app"); an entry with no page anywhere keeps its name but loses the dead link.
  * cities.related_cities: city slugs written with another name ("bengaluru") point to the city's slug ("bangalore").
  * nbfcs.deployed_apps: apps with no loan-app page keep their name but lose the dead link.
  * lenders.compare_pairs: a pair stored the other way round ("a-vs-b" vs "b-vs-a") uses the stored page's slug.
  * news_articles.related_news: every entry pointed at an article that does not exist; replaced with up to three real
    articles from the same category (newest first).

Usage: python scripts/fix_links.py [db] [--apply]
"""
import datetime as dt
import json
import re
import sqlite3
import sys

DB = next((a for a in sys.argv[1:] if not a.startswith("--")), "db/fikarta.db")
APPLY = "--apply" in sys.argv
TODAY = dt.date.today().isoformat()
c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
ALIAS = {
    "state-bank-of-india": "sbi", "kotak-mahindra-bank": "kotak-mahindra", "kotak": "kotak-mahindra", "fibe-earlysalary": "fibe",
    "earlysalary": "fibe", "fullerton-india-now-smfg-india-credit": "fullerton-india", "smfg-india-credit": "fullerton-india",
    "bajaj-finance": "bajaj-finserv", "idfc-first": "idfc-first-bank", "idfc": "idfc-first-bank", "home-credit-india": "home-credit",
    "navi-finserv": "navi", "money-view": "moneyview", "iifl": "iifl-finance", "indusind": "indusind-bank", "yes": "yes-bank",
}
CITY_ALIAS = {"bengaluru": "bangalore", "gurugram": "gurgaon", "mumbai-city": "mumbai", "new-delhi": "delhi"}
lenders = {r["slug"]: r["name"] for r in c.execute("SELECT slug, name FROM lenders")}
apps = {r["slug"] for r in c.execute("SELECT slug FROM loan_apps")}
cities = {r["slug"] for r in c.execute("SELECT slug FROM cities")}
comps = {r["slug"] for r in c.execute("SELECT slug FROM comparisons")}
stats = {}


def lender(s):
    s = (s or "").lower()
    if s in lenders:
        return s
    if s in ALIAS:
        return ALIAS[s]
    key = re.sub(r"[^a-z0-9]", "", re.sub(r"-(limited|ltd|private|pvt)$", "", s))
    for ls, name in lenders.items():
        if key and (key == re.sub(r"[^a-z0-9]", "", ls) or re.sub(r"[^a-z0-9]", "", name.lower()).startswith(key)):
            return ls
    return None


def save(tbl, key, field, old, new):
    if old == new:
        return
    stats[f"{tbl}.{field}"] = stats.get(f"{tbl}.{field}", 0) + 1
    if not APPLY:
        return
    c.execute(f"UPDATE {tbl} SET {field} = ? WHERE slug = ?", (json.dumps(new, ensure_ascii=False), key))
    c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on) VALUES(?,?,?,?,?,?,?,?)
                 ON CONFLICT(tbl,row_key,field) DO UPDATE SET old_value=COALESCE(data_verification.old_value, excluded.old_value),
                 new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url, checked_on=excluded.checked_on""",
              (tbl, key, f"links:{field}", json.dumps(old, ensure_ascii=False)[:2000], json.dumps(new, ensure_ascii=False)[:2000], "updated", "link check against existing pages", TODAY))


def fix_lender_items(tbl, field):
    for r in c.execute(f"SELECT slug, {field} FROM {tbl}").fetchall():
        try:
            items = json.loads(r[field] or "[]")
        except Exception:
            continue
        new = []
        for it in items:
            obj = it if isinstance(it, dict) else {"slug": it}
            s = (obj.get("slug") or "").lower()
            ls = lender(s)
            o = dict(obj)
            if ls:
                o["slug"] = ls
            elif s in apps:
                o["kind"] = "app"
            elif s:
                o.setdefault("name", s.replace("-", " ").title())
                o["slug"] = ""
            new.append(o if isinstance(it, dict) else (o["slug"] if o.get("slug") and "kind" not in o else o))
        save(tbl, r["slug"], field, items, new)


fix_lender_items("salaries", "eligible_lenders_json")
fix_lender_items("loan_amounts", "top_lenders_json")

for r in c.execute("SELECT slug, related_cities_json FROM cities").fetchall():
    items = json.loads(r["related_cities_json"] or "[]")
    new = []
    for it in items:
        s = CITY_ALIAS.get(it.get("slug"), it.get("slug"))
        if s in cities and s != r["slug"]:
            new.append({**it, "slug": s})
    save("cities", r["slug"], "related_cities_json", items, new)

for r in c.execute("SELECT slug, deployed_apps_json FROM nbfcs WHERE deployed_apps_json LIKE '%slug%'").fetchall():
    items = json.loads(r["deployed_apps_json"] or "[]")
    new = [it if (not isinstance(it, dict) or it.get("slug") in apps) else {**it, "slug": ""} for it in items]
    save("nbfcs", r["slug"], "deployed_apps_json", items, new)

for r in c.execute("SELECT slug, compare_pairs_json FROM lenders").fetchall():
    items = json.loads(r["compare_pairs_json"] or "[]")
    new = []
    for p in items:
        if p in comps:
            new.append(p)
            continue
        a, _, b = p.partition("-vs-")
        rev = f"{b}-vs-{a}"
        new.append(rev if rev in comps else p)  # other pairs are built from both lenders' rows by the API
    save("lenders", r["slug"], "compare_pairs_json", items, new)

news = [dict(r) for r in c.execute("SELECT slug, title, category, published_date FROM news_articles ORDER BY published_date DESC, id DESC")]
by_cat = {}
for n in news:
    by_cat.setdefault(n["category"] or "", []).append(n)
for n in news:
    cur = json.loads(c.execute("SELECT related_news_json FROM news_articles WHERE slug = ?", (n["slug"],)).fetchone()[0] or "[]")
    pool = [x for x in by_cat.get(n["category"] or "", []) if x["slug"] != n["slug"]] or [x for x in news if x["slug"] != n["slug"]]
    new = [{"title": x["title"], "url": f"/news/{x['slug']}"} for x in pool[:3]]
    save("news_articles", n["slug"], "related_news_json", cur, new)

if APPLY:
    c.commit()
print(("APPLIED " if APPLY else "DRY RUN ") + json.dumps(stats))
