"""Update loan apps' Google Play rating, review count and installs from each app's own Play Store listing.

The Play link for each app comes from RBI's Digital Lending Apps directory (the store link the regulated entity reported).
Values are written in place and logged in the data_verification ledger with the listing URL; an app with no Play link in
the directory, or whose listing is gone, keeps its current values and is logged 'unverifiable' / 'pending'.

Usage:
  python scripts/play_store_apps.py map <rbi_dla.json> <db> <out_map.json>     (match apps to Play links)
  python scripts/play_store_apps.py fetch <map.json> <db> [--apply]             (read listings, update)
"""
import collections
import concurrent.futures as cf
import datetime as dt
import json
import re
import sqlite3
import sys
import time

TODAY = dt.date.today().isoformat()
DROP = {"app", "loan", "loans", "instant", "personal", "the", "by", "india", "online", "credit", "money", "cash", "finance", "mobile", "banking"}


def norm(s):
    s = re.sub(r"\(.*?\)", " ", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", "", s)


def norm_loose(s):
    s = re.sub(r"\(.*?\)", " ", (s or "").lower())
    return "".join(w for w in re.findall(r"[a-z0-9]+", s) if w not in DROP)


def play_id(link):
    m = re.search(r"play\.google\.com/store/apps/details\?id=([A-Za-z0-9._]+)", link or "")
    return m.group(1) if m else None


def build_map(dla_path, db, out):
    dla = json.load(open(dla_path, encoding="utf-8"))
    by = collections.defaultdict(collections.Counter)
    by_loose = collections.defaultdict(collections.Counter)
    for r in dla:
        pid = play_id(r.get("link"))
        if pid and r.get("dla"):
            by[norm(r["dla"])][pid] += 1
            if norm_loose(r["dla"]):
                by_loose[norm_loose(r["dla"])][pid] += 1
    c = sqlite3.connect(db)
    res, miss = {}, []
    for slug, name in c.execute("SELECT slug, name FROM loan_apps"):
        cand = by.get(norm(name)) or (by_loose.get(norm_loose(name)) if len(norm_loose(name)) >= 4 else None)
        if cand:
            res[slug] = {"name": name, "play_id": cand.most_common(1)[0][0]}
        else:
            miss.append(name)
    json.dump(res, open(out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print("matched", len(res), "no Play link in RBI directory", len(miss))


def indian_installs(s):
    m = re.fullmatch(r"([\d.]+)([KMB]?)\+", s.strip())
    if not m:
        return None
    n = float(m.group(1)) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)]
    if n >= 1e7:
        return f"{n / 1e7:g}Cr+"
    if n >= 1e5:
        return f"{n / 1e5:g}L+"
    if n >= 1e3:
        return f"{n / 1e3:g}K+"
    return f"{int(n)}+"


def indian_count(n):
    s = str(int(n))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
    return head + "," + tail


def fetch_one(item):
    import requests
    slug, v = item
    url = f"https://play.google.com/store/apps/details?id={v['play_id']}&hl=en&gl=IN"
    for attempt in range(3):
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                                           "Accept-Language": "en-IN,en;q=0.9"}, timeout=20)
        except Exception as e:
            err = type(e).__name__
            time.sleep(2)
            continue
        if r.status_code == 404:
            return slug, url, {"gone": True}
        if r.status_code != 200:
            err = f"HTTP {r.status_code}"
            time.sleep(3)
            continue
        t = r.text
        out = {}
        m = re.search(r"Rated ([\d.]+) stars out of five stars", t)
        if m:
            out["rating"] = float(m.group(1))
        m = re.search(r">([\d.]+[KMB]?\+)</div><div class=\"g1rdde\">Downloads", t)
        if m:
            out["downloads"] = indian_installs(m.group(1))
        m = re.search(r">([\d.]+)([KMB]?) reviews<", t)
        if m:
            n = float(m.group(1)) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)]
            out["reviews_count"] = indian_count(n) + "+ Reviews"
        m = re.search(r"<h1[^>]*><span[^>]*>([^<]+)</span>", t)
        out["title"] = m.group(1) if m else None
        return slug, url, out
    return slug, url, {"error": err}


def fetch(map_path, db, apply):
    mp = json.load(open(map_path, encoding="utf-8"))
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    cur = {r["slug"]: r for r in c.execute("SELECT slug, name, rating, downloads, reviews_count FROM loan_apps")}
    stats = collections.Counter()
    with cf.ThreadPoolExecutor(6) as ex:
        results = list(ex.map(fetch_one, mp.items()))
    for slug, url, out in results:
        r = cur.get(slug)
        if r is None:
            continue
        if out.get("error"):
            stats["unreachable"] += 1
            continue
        if out.get("gone"):
            stats["listing_gone"] += 1
            if apply:
                c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on) VALUES('loan_apps',?,'rating',?,?,'unverifiable',?,?)
                             ON CONFLICT(tbl,row_key,field) DO UPDATE SET status=excluded.status, source_url=excluded.source_url, checked_on=excluded.checked_on""",
                          (slug, str(r["rating"]), str(r["rating"]), url + " (listing removed from Google Play)", TODAY))
            continue
        for f in ("rating", "downloads", "reviews_count"):
            if out.get(f) is None:
                continue
            st = "confirmed" if str(r[f]) == str(out[f]) else "updated"
            stats[f + "_" + st] += 1
            if apply:
                if st == "updated":
                    c.execute(f"UPDATE loan_apps SET {f}=? WHERE slug=?", (out[f], slug))
                c.execute("""INSERT INTO data_verification(tbl,row_key,field,old_value,new_value,status,source_url,checked_on) VALUES('loan_apps',?,?,?,?,?,?,?)
                             ON CONFLICT(tbl,row_key,field) DO UPDATE SET old_value=COALESCE(data_verification.old_value, excluded.old_value),
                             new_value=excluded.new_value, status=excluded.status, source_url=excluded.source_url, checked_on=excluded.checked_on""",
                          (slug, f, None if r[f] is None else str(r[f]), str(out[f]), st, url, TODAY))
    if apply:
        c.commit()
    print(dict(stats))
    for slug, url, out in results[:8]:
        print(slug, cur[slug]["rating"] if slug in cur else None, cur[slug]["downloads"] if slug in cur else None, "->", out)


if __name__ == "__main__":
    if sys.argv[1] == "map":
        build_map(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        fetch(sys.argv[2], sys.argv[3], "--apply" in sys.argv)
