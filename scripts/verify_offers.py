"""Verify the lender offers table against the lenders' own web pages.

For every row, the official source page is opened in a real (headless) browser and each number is searched for in the
page text. A number is kept only if it appears on that page; otherwise it is set to null (shown as "not published")
and the reason is written to the report. A row is kept only if its interest rate (rate_min) is confirmed.

Usage:
  python scripts/verify_offers.py <input dir with offers_*.json> <output json> <report md>
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import re
import sys
from typing import Any, Dict, List

NUM_FIELDS = ["rate_min", "rate_max", "amount_min", "amount_max", "tenure_min_m", "tenure_max_m", "min_score", "max_foir", "min_income"]


def _rate_forms(v: float) -> List[str]:
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    forms = {f"{v:.2f}", s + "%", s + " %", s + "% p.a", s + "%p.a"}
    if "." in s:
        forms.add(s)  # 10.25 is specific enough on its own
    # monthly rates converted to yearly (x12) by the researchers: accept the monthly figure too
    m = v / 12
    for mm in {f"{m:.2f}".rstrip("0").rstrip("."), f"{m:.1f}".rstrip("0").rstrip(".")}:
        if mm and float(mm) * 12 == round(v, 2):
            forms |= {mm + "%", mm + " %", mm + "% per month", mm + "% p.m"}
    return list(forms)


def _indian(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


def _amount_forms(n: int) -> List[str]:
    f = {_indian(n), f"{n:,}", str(n)}
    if n % 100000 == 0 and n < 10000000:
        k = n // 100000
        f |= {f"{k} lakh", f"{k} Lakh", f"{k} lac", f"{k} Lac", f"{k}L", f"{k} L", f"{k} lakhs", f"{k} Lakhs"}
    if n % 50000 == 0 and n < 10000000 and n % 100000:
        k = n / 100000
        f |= {f"{k:g} lakh", f"{k:g} Lakh"}
    if n % 10000000 == 0:
        k = n // 10000000
        f |= {f"{k} crore", f"{k} Crore", f"{k} Cr", f"{k}Cr", f"{k} cr"}
    if n % 1000 == 0 and n < 100000:
        f |= {f"{n // 1000}k", f"{n // 1000}K", f"{n // 1000},000"}
    return list(f)


def _tenure_forms(m: int) -> List[str]:
    f = {f"{m} month", f"{m} Month", f"{m}months", f"{m} mth"}
    if m % 12 == 0:
        y = m // 12
        f |= {f"{y} year", f"{y} Year", f"{y} yr", f"{y}years", f"{y} Yrs"}
    return list(f)


def found(field: str, v: Any, text: str) -> bool:
    if v is None:
        return True
    t = text.replace(" ", " ")
    if field.startswith("rate") or field == "max_foir":
        forms = _rate_forms(float(v))
    elif field.startswith("amount") or field == "min_income":
        forms = _amount_forms(int(v))
    elif field.startswith("tenure"):
        forms = _tenure_forms(int(v))
    else:
        forms = [str(v)]
    return any(re.search(r"(?<![\d.])" + re.escape(x), t) for x in forms)


async def pdf_text(ctx, url: str) -> str:
    """PDF sources (rate disclosures, schedules of charges): read in memory, never saved."""
    import io
    from pypdf import PdfReader
    r = await ctx.request.get(url, timeout=60000)
    if not r.ok:
        return f"__ERROR__ HTTP {r.status}"
    data = await r.body()
    return "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(data)).pages[:40])


async def page_text(ctx, url: str) -> str:
    if url.lower().split("?")[0].endswith(".pdf"):
        try:
            return await pdf_text(ctx, url)
        except Exception as e:  # noqa: BLE001
            return f"__ERROR__ {type(e).__name__}"
    p = await ctx.new_page()
    try:
        await p.goto(url, wait_until="domcontentloaded", timeout=45000)
        await p.wait_for_timeout(3500)
        # all text the lender published on the page, including collapsed tabs and accordions (innerText skips hidden
        # elements, where rate tables usually sit), plus the title and description; scripts and styles removed
        txt = await p.evaluate("""() => {
            if (!document.body) return '';
            const b = document.body.cloneNode(true);
            b.querySelectorAll('script,style,noscript,template').forEach(e => e.remove());
            const meta = (document.querySelector('meta[name=description]') || {}).content || '';
            return document.title + ' \\n ' + meta + ' \\n ' + b.textContent.replace(/\\s+/g, ' ');
        }""")
        if url.lower().endswith(".pdf") or len(txt) < 200:
            txt += " " + (await p.content())
        return txt
    except Exception as e:  # noqa: BLE001
        if "Download is starting" in str(e):  # served as a file download: read it as a PDF
            try:
                return await pdf_text(ctx, url)
            except Exception as e2:  # noqa: BLE001
                return f"__ERROR__ {type(e2).__name__}"
        return f"__ERROR__ {type(e).__name__}"
    finally:
        await p.close()


async def main(indir: str, out: str, report: str):
    from playwright.async_api import async_playwright
    rows: List[Dict[str, Any]] = []
    for f in sorted(pathlib.Path(indir).glob("offers_*.json")):
        rows += json.loads(f.read_text(encoding="utf-8"))
    for r in rows:  # rates worked out by a researcher (benchmark + spread) are not published numbers
        if "derived" in (r.get("notes") or "").lower():
            r["rate_min"] = r["rate_max"] = None
    urls = sorted({r["source_url"] for r in rows if r.get("source_url")})
    texts: Dict[str, str] = {}
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        ctx = await b.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                                  locale="en-IN")
        sem = asyncio.Semaphore(4)

        async def one(u):
            async with sem:
                texts[u] = await page_text(ctx, u)
                print(("ok   " if not texts[u].startswith("__ERROR__") else "FAIL ") + u, flush=True)
        await asyncio.gather(*(one(u) for u in urls))
        await b.close()
    kept, lines = [], ["# Lender offers verification", "", "| Lender | Product | Result |", "|---|---|---|"]
    for r in rows:
        t = texts.get(r.get("source_url") or "", "__ERROR__ no url")
        if t.startswith("__ERROR__"):
            lines.append(f"| {r['lender']} | {r['product']} | page did not open ({t[10:]}) |")
            continue
        dropped = []
        for k in NUM_FIELDS:
            if r.get(k) is not None and not found(k, r[k], t):
                dropped.append(f"{k}={r[k]}")
                r[k] = None
        if r.get("rate_min") is None:
            lines.append(f"| {r['lender']} | {r['product']} | dropped: rate not on page ({', '.join(dropped) or 'no rate'}) |")
            continue
        r["verified_on"] = r.get("checked_on")
        r.pop("logo_url", None) if not r.get("logo_url") else None
        kept.append(r)
        lines.append(f"| {r['lender']} | {r['product']} | kept" + (f"; removed {', '.join(dropped)}" if dropped else "") + " |")
    pathlib.Path(out).write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
    lines += ["", f"Rows in: {len(rows)}. Kept (rate confirmed on the lender's page): {len(kept)}."]
    pathlib.Path(report).write_text("\n".join(lines), encoding="utf-8")
    print(f"rows {len(rows)} kept {len(kept)}")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4]))
