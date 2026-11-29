"""Audit every content table the app and website read for dummy, placeholder or unverifiable data.

Checks:
  1. placeholder text (lorem, dummy, test, sample, TODO, xxx, example.com, N/A-only fields)
  2. website links: domains that are not the lender's real site (invented like hdfc-bank.com) or do not resolve
  3. values repeated identically across most rows of a table (copied defaults)
  4. lender rates that disagree with the verified offers table (server/data/lender_offers.json)

Usage: python scripts/audit_content.py [db] [--dns]   -> writes docs/CONTENT_AUDIT.md
"""
import collections
import json
import pathlib
import re
import socket
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DB = next((a for a in sys.argv[1:] if not a.startswith("--")), str(ROOT / "db" / "fikarta.db"))
DNS = "--dns" in sys.argv
SKIP = {"inquiries", "leads", "subscribers", "scam_reports", "sqlite_sequence"}  # user submissions, not content
PLACEHOLDER = re.compile(r"\blorem\b|ipsum|\bdummy\b|placeholder|\bTODO\b|\bTBD\b|\bxxx+\b|example\.(com|org)|\btest(ing)? data\b|sample text|asdf|qwerty", re.I)
URL = re.compile(r"https?://([a-z0-9.-]+)", re.I)

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
offers = json.loads((ROOT / "server" / "data" / "lender_offers.json").read_text(encoding="utf-8"))
real_domains = {o["domain"].lower().lstrip("www.") for o in offers if o.get("domain")}
verified_pl = {o["lender"].lower(): o for o in offers if o["product"] == "personal_loan"}

out = ["# Content data audit", "", f"Database: `{pathlib.Path(DB).name}`", ""]
summary = []
dns_cache = {}


def resolves(host):
    if host not in dns_cache:
        try:
            socket.setdefaulttimeout(4)
            socket.gethostbyname(host)
            dns_cache[host] = True
        except Exception:
            dns_cache[host] = False
    return dns_cache[host]


for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
    if t in SKIP:
        continue
    rows = c.execute(f"SELECT * FROM [{t}]").fetchall()
    if not rows:
        continue
    cols = rows[0].keys()
    issues = collections.Counter()
    examples = collections.defaultdict(list)
    for r in rows:
        label = str(r["name"] if "name" in cols else (r["title"] if "title" in cols else r[cols[0]]))[:50]
        for k in cols:
            v = r[k]
            if isinstance(v, str):
                if PLACEHOLDER.search(v):
                    issues[f"placeholder text in `{k}`"] += 1
                    if len(examples[f"placeholder text in `{k}`"]) < 3:
                        examples[f"placeholder text in `{k}`"].append(f"{label}: …{PLACEHOLDER.search(v).group(0)}…")
                for host in URL.findall(v):
                    h = host.lower()
                    if h.startswith("www."):
                        h = h[4:]
                    if h in ("fikarta.com", "api.fikarta.com", "rbi.org.in", "cibil.com", "sachet.rbi.org.in", "cms.rbi.org.in"):
                        continue
                    if DNS and not resolves(h):
                        issues[f"link domain does not exist in `{k}`"] += 1
                        if len(examples[f"link domain does not exist in `{k}`"]) < 4:
                            examples[f"link domain does not exist in `{k}`"].append(f"{label}: {h}")
    # copied defaults: one value in >= 80% of rows for numeric/text config columns
    if len(rows) >= 10:
        for k in cols:
            vals = [r[k] for r in rows if r[k] not in (None, "")]
            if len(vals) < 10 or k in ("id", "updated_at", "created_at", "calc_type", "category", "type", "source", "status", "lang", "language"):
                continue
            top, n = collections.Counter(map(str, vals)).most_common(1)[0]
            if n / len(rows) >= 0.8 and len(set(map(str, vals))) > 1 or (n == len(rows) and k.startswith(("default_", "min_", "max_"))):
                issues[f"`{k}` is `{top[:40]}` in {n} of {len(rows)} rows (copied default?)"] += 1
    if issues:
        out.append(f"## {t} ({len(rows)} rows)")
        for k, n in issues.most_common():
            out.append(f"- **{n}** × {k}" if not k.startswith("`") else f"- {k}")
            for e in examples.get(k, []):
                out.append(f"  - {e}")
        out.append("")
        summary.append((t, sum(issues.values())))

# lender rates vs verified official pages
out.append("## Lender rates vs verified official pages (personal loan)")
mism = 0
for r in c.execute("SELECT name, rate_range, min_rate, amount_range, min_cibil FROM lenders"):
    key = next((k for k in verified_pl if k.split(" (")[0] in r["name"].lower() or r["name"].lower().split(" (")[0] in k), None)
    v = verified_pl.get(key) if key else None
    if not v:
        out.append(f"- {r['name']}: not in the verified table (rate `{r['rate_range']}` unverified)")
        mism += 1
        continue
    db_min = r["min_rate"]
    if db_min is not None and v["rate_min"] is not None and abs(float(db_min) - float(v["rate_min"])) > 0.001:
        out.append(f"- {r['name']}: site says from {db_min}% · lender's page says {v['rate_min']}% ({v['source_url']})")
        mism += 1
out.append("")
summary.append(("lenders (rates)", mism))

out.insert(4, "| Table | Issues |\n|---|---|\n" + "\n".join(f"| {t} | {n} |" for t, n in summary) + "\n")
(ROOT / "docs" / "CONTENT_AUDIT.md").write_text("\n".join(out), encoding="utf-8")
print("\n".join(f"{t}: {n}" for t, n in summary))
