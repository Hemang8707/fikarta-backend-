"""Fill missing lender logos from Wikidata's official-logo property (P154), via Wikimedia Commons.

For each lender with no logo in server/static/logos, find its Wikipedia article, read the Wikidata item's logo file
(P154) and save a 256px render as <slug>.png (128x128 tile). Lenders not on Wikidata keep initials in the app.

Usage: python scripts/fetch_logos_wiki.py [--all]   (--all also replaces site icons with the Wikidata logo)
"""
from __future__ import annotations

import io
import json
import pathlib
import sys
import time

import requests
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent / "server"
OUT = ROOT / "static" / "logos"
UA = {"User-Agent": "LenderLogoFetcher/1.0 (logo cache for a lender comparison table)"}
W = "https://en.wikipedia.org/w/api.php"
WD = "https://www.wikidata.org/w/api.php"


def get(url, params):
    for i in range(5):
        r = requests.get(url, params=params, headers=UA, timeout=30)
        if r.status_code == 200 and r.text.strip().startswith("{"):
            return r.json()
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"HTTP {r.status_code}")


def matches(name: str, fname: str) -> bool:
    """The logo file name must mention the lender (e.g. 'HDFC Bank Logo.svg' for HDFC Bank), never a parent brand."""
    f = fname.lower().replace("_", " ")
    key = [w for w in name.lower().replace("&", " ").replace("(", " ").replace(")", " ").split()
           if len(w) > 2 and w not in ("bank", "finance", "financial", "india", "limited", "ltd", "small", "the", "services", "housing", "company")]
    return bool(key) and all(k[:5] in f.replace(" ", "") or k in f for k in key[:2])


def wiki_title(name: str):
    for q in (name, name + " India", name.replace("(India)", "").strip()):
        r = get(W, {"action": "query", "list": "search", "srsearch": q, "srlimit": 3, "format": "json"})
        for hit in r.get("query", {}).get("search", []):
            t = hit["title"]
            words = [w for w in name.lower().replace("&", " ").split() if len(w) > 2 and w not in ("bank", "finance", "india", "limited", "ltd")]
            if not words or any(w in t.lower() for w in words):
                return t
    return None


def logo_file(title: str):
    r = get(W, {"action": "query", "prop": "pageprops", "titles": title, "format": "json", "redirects": 1})
    pages = r.get("query", {}).get("pages", {})
    qid = next((p.get("pageprops", {}).get("wikibase_item") for p in pages.values()), None)
    if not qid:
        return None
    c = get(WD, {"action": "wbgetclaims", "entity": qid, "property": "P154", "format": "json"})
    claims = c.get("claims", {}).get("P154", [])
    return claims[0]["mainsnak"]["datavalue"]["value"] if claims else None


def commons_search(name: str):
    """Commons file search ('<lender> logo'), used when Wikidata has no logo; the name check still applies."""
    r = get("https://commons.wikimedia.org/w/api.php", {"action": "query", "list": "search", "srnamespace": 6,
                                                        "srsearch": f"{name} logo", "srlimit": 10, "format": "json"})
    for hit in r.get("query", {}).get("search", []):
        f = hit["title"].split(":", 1)[1]
        if "logo" in f.lower() and matches(name, f) and f.lower().rsplit(".", 1)[-1] in ("svg", "png", "jpg", "jpeg", "webp"):
            return f
    return None


def save(slug: str, fname: str) -> bool:
    url = "https://commons.wikimedia.org/wiki/Special:FilePath/" + requests.utils.quote(fname.replace(" ", "_")) + "?width=256"
    r = requests.get(url, headers=UA, timeout=30)
    if r.status_code != 200 or len(r.content) < 200:
        return False
    im = Image.open(io.BytesIO(r.content)).convert("RGBA")
    bg = Image.new("RGBA", im.size, (255, 255, 255, 0))
    im = Image.alpha_composite(bg, im)
    im = im.crop(im.getbbox() or (0, 0, *im.size))
    sc = min(256 / im.size[0], 128 / im.size[1])
    im = im.resize((max(1, round(im.size[0] * sc)), max(1, round(im.size[1] * sc))), Image.LANCZOS)
    im.save(OUT / f"{slug}.png", optimize=True)
    return True


def main():
    replace_all = "--all" in sys.argv
    rows = json.loads((ROOT / "data" / "lender_offers.json").read_text(encoding="utf-8"))
    lenders = {}
    for r in rows:
        lenders.setdefault(r["slug"], r["lender"])
    OUT.mkdir(parents=True, exist_ok=True)
    got, miss = [], []
    for slug, name in sorted(lenders.items()):
        if (OUT / f"{slug}.png").exists() and not replace_all:
            continue
        try:
            t = wiki_title(name)
            f = logo_file(t) if t else None
            if not (f and matches(name, f)):
                f = commons_search(name)
            if f and save(slug, f):
                got.append(f"{slug} <- {f}")
            else:
                miss.append(slug)
        except Exception as e:  # noqa: BLE001
            miss.append(f"{slug} ({type(e).__name__})")
        time.sleep(2.0)  # be polite to Wikimedia
    print("added:", *got, sep="\n  ")
    print("still initials:", ", ".join(miss))


if __name__ == "__main__":
    main()
