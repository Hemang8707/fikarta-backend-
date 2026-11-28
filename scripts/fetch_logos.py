"""Lender logos for the offer cards: each lender's own site icon (apple-touch-icon or largest declared icon),
saved as a 128px PNG in server/static/logos/<slug>.png and served from Fikarta's server (users' phones never
contact the lender's site just to show a logo). Lenders without a usable icon fall back to initials in the app.

Usage: python scripts/fetch_logos.py
"""
from __future__ import annotations

import asyncio
import io
import json
import pathlib
from urllib.parse import urljoin

ROOT = pathlib.Path(__file__).resolve().parent.parent / "server"
OUT = ROOT / "static" / "logos"


async def icon_for(ctx, domain: str):
    p = await ctx.new_page()
    try:
        await p.goto(f"https://{domain}/", wait_until="domcontentloaded", timeout=40000)
        await p.wait_for_timeout(2500)
        links = await p.evaluate("""() => [...document.querySelectorAll('link[rel*=icon]')].map(l => ({href: l.href, rel: l.rel, sizes: l.sizes ? l.sizes.value : ''}))""")
        base = p.url
    except Exception:  # noqa: BLE001
        return None
    finally:
        await p.close()

    def score(l):
        s = 0
        if "apple-touch-icon" in l["rel"]:
            s += 500
        try:
            s += max(int(x.split("x")[0]) for x in l["sizes"].split()) if l["sizes"] and l["sizes"] != "any" else 0
        except ValueError:
            pass
        if l["href"].endswith(".svg"):
            s -= 1000  # needs a renderer; skip unless nothing else
        return s
    cands = sorted(links, key=score, reverse=True) + [{"href": urljoin(base, "/apple-touch-icon.png")}, {"href": urljoin(base, "/favicon.ico")}]
    for c in cands:
        try:
            r = await ctx.request.get(c["href"], timeout=20000)
            if r.ok:
                data = await r.body()
                if len(data) > 200:
                    return data
        except Exception:  # noqa: BLE001
            continue
    return None


async def main():
    from PIL import Image
    from playwright.async_api import async_playwright
    rows = json.loads((ROOT / "data" / "lender_offers.json").read_text(encoding="utf-8"))
    lenders = {}
    for r in rows:
        lenders.setdefault(r["slug"], r["domain"])
    OUT.mkdir(parents=True, exist_ok=True)
    got, miss = [], []
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        ctx = await b.new_context(locale="en-IN")
        sem = asyncio.Semaphore(4)

        async def one(slug, domain):
            async with sem:
                data = await icon_for(ctx, domain)
            if not data:
                miss.append(slug)
                return
            try:
                im = Image.open(io.BytesIO(data))
                if getattr(im, "n_frames", 1) > 1 or im.format == "ICO":
                    im = max((im.copy() for _ in [0]), key=lambda x: x.size[0])
                im = im.convert("RGBA")
                if min(im.size) < 32:
                    miss.append(slug)
                    return
                im = im.crop(im.getbbox() or (0, 0, *im.size))
                sc = min(256 / im.size[0], 128 / im.size[1])  # fill the tile: small favicons are scaled up
                im = im.resize((max(1, round(im.size[0] * sc)), max(1, round(im.size[1] * sc))), Image.LANCZOS)
                im.save(OUT / f"{slug}.png", optimize=True)
                got.append(slug)
            except Exception:  # noqa: BLE001
                miss.append(slug)
        await asyncio.gather(*(one(s, d) for s, d in lenders.items()))
        await b.close()
    print(f"logos {len(got)} of {len(lenders)}; initials for: {', '.join(sorted(miss))}")


if __name__ == "__main__":
    asyncio.run(main())
