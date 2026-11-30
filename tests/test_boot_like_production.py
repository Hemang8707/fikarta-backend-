"""The production server loads the app as `server.main` from the backend folder (gunicorn server.main:app).
Importing it the same way here catches imports that only work when the working directory is server/."""
import importlib
import os
import pathlib
import subprocess
import sys


def test_app_imports_as_server_main():
    root = pathlib.Path(__file__).resolve().parent.parent
    env = {**os.environ, "FIKARTA_AI_DISABLED": "1", "PYTHONPATH": str(root)}
    r = subprocess.run([sys.executable, "-c", "import server.main as m; assert m.app"], cwd=str(root), env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]


def test_verified_view_hides_template_terms():
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "server"))
    vv = importlib.import_module("verified_view")
    row = {"slug": "x", "name": "X", "apr_range": "14% – 32%", "min_amount": "₹2,000", "rating": 4.9, "status_verdict": "Listed in RBI's DLA directory",
           "rbi_records_json": '[{"regulated_entity": "IDFC FIRST BANK LIMITED", "entity_type": "BANK"}]'}
    v = vv.app_view(row, {})
    assert v["apr_range"] is None and v["min_amount"] is None and v["rating"] is None
    assert v["tagline"] == "Digital lending app of IDFC First Bank Limited (bank)"
    v2 = vv.app_view(row, {"rating": "https://play.google.com/store/apps/details?id=x"})
    assert v2["rating"] == 4.9
