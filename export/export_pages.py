"""Write the website's runtime data files from the verified database (same shape the pages already read).

  public/data/nbfcs/<slug>.json          one NBFC / bank (with features, deployed_apps parsed)
  public/data/loan-apps/<slug>.json      one loan app (with pros, cons, nbfc_partners, rbi_records parsed)
  public/data/all_nbfcs_directory.json   search index for the NBFC pages
  public/data/all_apps_index.json        loan app directory
  public/data/all_grievance_lenders.json lenders with grievance contacts (grievance hub)
  src/data/all_grievance_lenders.json    same, bundled

Usage: python export/export_pages.py <db> <fikarta-web dir>
"""
import json
import os
import sys

DB, WEB = sys.argv[1], sys.argv[2]
import sqlite3

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
pub = os.path.join(WEB, "public", "data")


def parse(d, pairs):
    for src, dst in pairs:
        try:
            d[dst] = json.loads(d.get(src) or "[]")
        except Exception:
            d[dst] = []
    return d


def dump(path, obj, indent=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)


nb = [parse(dict(r), [("features_json", "features"), ("deployed_apps_json", "deployed_apps")]) for r in c.execute("SELECT * FROM nbfcs ORDER BY name")]
for d in nb:
    dump(os.path.join(pub, "nbfcs", d["slug"] + ".json"), d, 2)
dir_keys = ("slug", "name", "legal_name", "cor_number", "category", "classification", "cin", "rbi_regional_office", "grievance_officer", "grievance_email", "address", "cor_status")
dump(os.path.join(pub, "all_nbfcs_directory.json"), [{k: d.get(k) for k in dir_keys} for d in nb])
g_keys = ("slug", "name", "legal_name", "cor_number", "category", "grievance_officer", "grievance_email", "grievance_phone", "address", "rbi_registered_email", "website", "cor_status")
griev = [{k: d.get(k) for k in g_keys} for d in sorted(nb, key=lambda x: x["slug"])
         if d.get("grievance_officer") or d.get("grievance_email") or d.get("grievance_phone") or d.get("rbi_registered_email")]
dump(os.path.join(pub, "all_grievance_lenders.json"), griev)
dump(os.path.join(WEB, "src", "data", "all_grievance_lenders.json"), griev)

apps = [parse(dict(r), [("pros_json", "pros"), ("cons_json", "cons"), ("nbfc_partners_json", "nbfc_partners"), ("rbi_records_json", "rbi_records")])
        for r in c.execute("SELECT * FROM loan_apps ORDER BY name")]
ver = {}
for r in c.execute("SELECT row_key, field, source_url, checked_on FROM data_verification WHERE tbl='loan_apps' AND status IN ('updated','confirmed') AND source_url LIKE 'https://play.google.com%'"):
    ver.setdefault(r["row_key"], {})[r["field"]] = {"source": r["source_url"], "checked_on": r["checked_on"]}
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import verified_view  # noqa: E402

_vf = verified_view.verified_fields(c, [d["slug"] for d in apps])
apps = [verified_view.app_view(d, _vf.get(d["slug"], {})) for d in apps]
for d in apps:
    d["partners"] = d["nbfc_partners"]
    d["verified"] = ver.get(d["slug"], {})
    dump(os.path.join(pub, "loan-apps", d["slug"] + ".json"), d, 2)
idx_keys = ("slug", "name", "developer", "rating", "status_verdict", "max_amount", "apr_range", "downloads")
dump(os.path.join(pub, "all_apps_index.json"), [{k: d.get(k) for k in idx_keys} for d in apps])
offers = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server", "data", "lender_offers.json"), encoding="utf-8"))
keep = ("lender", "product", "type", "rate_min", "rate_max", "amount_min", "amount_max", "tenure_min_m", "tenure_max_m", "fee", "min_score", "min_income", "source_url", "checked_on")
dump(os.path.join(WEB, "src", "data", "verified_offers.json"), [{k: o.get(k) for k in keep} for o in offers])
print({"offers": len(offers), "nbfcs": len(nb), "grievance": len(griev), "apps": len(apps), "apps_with_play_data": len(ver)})
