"""What the app and website show for a loan app: only facts we could verify.

The database keeps every stored value (nothing deleted), but APR, amounts and tenure for loan apps were never published in
RBI's directory and were filled from a template (the verification ledger marks them 'unverifiable'), ratings for many apps
did not come from Google Play, and pros/cons/taglines were generic text copied across apps. Showing those as facts is wrong,
so this view:
  * keeps a field only when the ledger says it was updated/confirmed from a real source (Google Play listing, RBI directory);
  * builds pros, cons and the tagline from those verified facts only.
"""
import json
import sqlite3
from typing import Dict, Iterable, List

TERMS = ("apr_range", "min_amount", "max_amount", "tenure_range")
PLAY = ("rating", "downloads", "reviews_count")


def has_ledger(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='data_verification'").fetchone() is not None


def verified_fields(conn: sqlite3.Connection, slugs: Iterable[str]) -> Dict[str, Dict[str, str]]:
    slugs = list(slugs)
    out: Dict[str, Dict[str, str]] = {}
    if not has_ledger(conn):
        return out
    for i in range(0, len(slugs), 500):
        part = slugs[i:i + 500]
        q = ",".join("?" * len(part))
        for slug, field, src in conn.execute(
                f"SELECT row_key, field, COALESCE(source_url,'') FROM data_verification WHERE tbl='loan_apps' AND status IN ('updated','confirmed') AND row_key IN ({q})", part):
            out.setdefault(slug, {})[field] = src
    return out


_KEEP_CASE_SKIP = {"BANK", "LTD", "LTD.", "CO", "AND", "OF", "THE", "PVT", "PVT.", "INDIA"}


def _nice(name: str) -> str:
    """Title case for RBI's upper-case names, keeping short acronyms (IDFC, PNB, SBI, HDB) as they are."""
    out = []
    for w in name.split():
        out.append(w if (w.isupper() and len(w) <= 4 and w not in _KEEP_CASE_SKIP) else w.capitalize())
    return " ".join(out).replace(" Ltd.", " Ltd").replace("Pvt.", "Pvt")


def _records(d: dict) -> list:
    recs = d.get("rbi_records")
    if recs is None:
        try:
            recs = json.loads(d.get("rbi_records_json") or "[]")
        except Exception:
            recs = []
    return [r for r in recs if isinstance(r, dict) and r.get("regulated_entity")]


def _entity(d: dict) -> str:
    recs = _records(d)
    if not recs:
        return ""
    name = _nice(recs[0]["regulated_entity"].split("(")[0].strip())
    kind = (recs[0].get("entity_type") or "").strip().upper()
    first = f"{name}{' (' + ('bank' if kind == 'BANK' else 'NBFC') + ')' if kind in ('BANK', 'NBFC') else ''}"
    n = len({r["regulated_entity"].split("(")[0].strip().upper() for r in recs})
    return first if n == 1 else f"{n} regulated entities, including {first}"


def app_view(d: dict, ver: Dict[str, str]) -> dict:
    """Return a copy of a loan-app row fit to show: unverified values hidden, pros/cons/tagline from verified facts."""
    v = dict(d)
    for f in TERMS:
        if f not in ver:
            v[f] = None
    for f in PLAY:
        if "play.google.com" not in ver.get(f, ""):
            v[f] = None
    listed = (v.get("status_verdict") or "").lower().startswith(("listed", "regulated entity"))
    ent = _entity(v)
    pros: List[str] = []
    if listed:
        pros.append(v["status_verdict"])
    if ent:
        pros.append(f"Lends through {ent}")
    if v.get("rating") is not None:
        pros.append(f"Google Play rating {v['rating']}" + (f" ({v['reviews_count']})" if v.get("reviews_count") else ""))
    if v.get("downloads"):
        pros.append(f"{v['downloads']} installs on Google Play")
    cons = ["Not found in RBI's list of digital lending apps: confirm the lender on RBI's website before sharing any details"] if not listed else [
        "Interest rate and fees are not in RBI's directory: check the Key Fact Statement in the app before you accept"]
    v["pros"], v["cons"] = pros, cons
    v["pros_json"], v["cons_json"] = json.dumps(pros, ensure_ascii=False), json.dumps(cons, ensure_ascii=False)
    v["tagline"] = (f"Digital lending app of {ent}" if " regulated entities" not in ent else f"Digital lending app working with {ent}") if ent else (v.get("status_verdict") or None)
    v["verified_fields"] = sorted(ver)
    return v
