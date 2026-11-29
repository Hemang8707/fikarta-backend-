"""Stress-test Fikarta AI on one real bureau report: every section, every active account, derived questions, Hinglish.

Runs the real pipeline (upload -> /chat with channel=web or app) in a THROWAWAY database, with the AI keys from the
server .env. Each question has the facts the answer must contain (numbers in any Indian/plain format, dates in any common
format, names). Writes a Markdown report with every question, the answer and pass/fail.

Usage (on the server, from a copy of the backend):
  python scripts/stress_report_ai.py <report.pdf> <out.md> [web|app]
"""
import datetime as dt
import os
import re
import sys
import tempfile

PDF, OUT = sys.argv[1], sys.argv[2]
CHANNEL = sys.argv[3] if len(sys.argv) > 3 else "web"
TMP = tempfile.mkdtemp(prefix="fk-stress-", dir=os.environ.get("TMPDIR", "/home/ubuntu"))
os.environ["MOBILE_DATABASE_PATH"] = os.path.join(TMP, "mobile.db")
os.environ["MOBILE_SECRET_PATH"] = os.path.join(TMP, "secret")
os.environ["FIKARTA_JWT_SECRET"] = "stress-" + "s" * 40
os.environ.pop("FIKARTA_AI_DISABLED", None)
os.environ.pop("SUREPASS_TOKEN", None)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

import io  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from pypdf import PdfReader  # noqa: E402

import main  # noqa: E402
import pdf_reports  # noqa: E402

os.environ.pop("SUREPASS_TOKEN", None)
client = TestClient(main.app)
data = open(PDF, "rb").read()
truth = pdf_reports.parse_crif_pdf("\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages))
S = truth["bureau_summary"]
accts = truth["accounts"]
active = [a for a in accts if a["status"] == "Active"]
closed = [a for a in accts if a["status"] == "Closed"]


def ind(n):
    s = str(int(n))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return ",".join(([head] if head else []) + parts + [tail])


def money(n):
    n = int(float(n))
    forms = {str(n), ind(n), f"{n:,}"}
    if n >= 100000:
        lk = n / 100000
        forms |= {f"{lk:.2f} lakh", f"{lk:.1f} lakh", f"{lk:.2f}L", f"{lk:.2f} L"}
    return forms


def date(d):
    x = dt.date.fromisoformat(d)
    return {d, x.strftime("%d/%m/%Y"), x.strftime("%d-%m-%Y"), f"{x.day} {x.strftime('%B')} {x.year}", f"{x.day} {x.strftime('%b')} {x.year}",
            f"{x.strftime('%B')} {x.day}, {x.year}", f"{x.strftime('%d')} {x.strftime('%B')} {x.year}", f"{x.strftime('%d')} {x.strftime('%b')} {x.year}"}


def short(name):
    return name.split()[0].title()


Q = []  # (question, [requirement sets]) ; each requirement set: any of its tokens must appear
Q += [("What is my credit score?", [{str(truth["score"])}]),
      ("Which bureau is this report from and what is its date?", [{"CRIF"}, date(truth["report_date"])]),
      ("What score grade did CRIF give me?", [{S.get("score_grade", "A")}]),
      ("How many accounts are on my report in total?", [{str(S["accounts_total"])}]),
      ("How many active accounts do I have?", [{str(S["accounts_active"])}]),
      ("How many of my accounts are closed?", [{str(len(closed))}]),
      ("Do I have any overdue accounts?", [{"0", "no overdue", "none", "No overdue", "not have any overdue", "don't have any overdue"}]),
      ("What is my total outstanding balance?", [money(S["outstanding_total"])]),
      ("How much of my outstanding is secured and how much unsecured?", [money(S["outstanding_secured"]), money(S["outstanding_unsecured"])]),
      ("What is the total sanctioned amount across my accounts?", [money(S["sanctioned_total"])]),
      ("How many lenders have I borrowed from, and how many are active?", [{str(S["lenders_total"])}, {str(S["lenders_active"])}]),
      ("How many enquiries are on my report in the last 2 years?", [{"0", "no enquir", "No enquir", "zero", "none", "no hard enquir", "No hard enquir"}]),
      ("What income does my report show?", [money(truth["profile"]["stated_income"])]),
      ("What occupation is reported on my report?", [{"Salaried", "salaried"}]),
      ("Mera credit score kitna hai?", [{str(truth["score"])}]),
      ("Meri total outstanding kitni hai?", [money(S["outstanding_total"])])]
for a in active:
    L = short(a["lender"])
    t = a["type"].lower()
    if a.get("balance") is not None:
        Q.append((f"What is the balance on my {a['lender'].title()} {t}?", [money(a["balance"])]))
    if a.get("opened"):
        Q.append((f"When did I open my {L} {t}?", [date(a["opened"])]))
    if a.get("emi"):
        Q.append((f"What is the EMI of my {L} {t}?", [money(a["emi"])]))
    if a.get("interest_rate"):
        Q.append((f"What interest rate is on my {L} {t}?", [{a["interest_rate"], a["interest_rate"].rstrip("0").rstrip(".")}]))
    if a.get("tenure_months"):
        Q.append((f"What is the tenure of my {L} {t}?", [{str(a["tenure_months"])}]))
    if a["type"] == "Credit Card" and a.get("limit"):
        Q.append((f"What is the credit limit on my {L} credit card?", [money(a["limit"])]))
    if a["type"] == "Credit Card" and a.get("cash_limit"):
        Q.append((f"What is the cash limit on my {L} credit card?", [money(a["cash_limit"])]))
for a in closed[:6]:
    if a.get("closed_date"):
        Q.append((f"When was my {a['lender'].title()} {a['type'].lower()} closed?", [date(a["closed_date"])]))
for a in active:
    L = short(a["lender"])
    t = a["type"].lower()
    if a.get("last_payment_date"):
        Q.append((f"When did I last pay my {L} {t}?", [date(a["last_payment_date"])]))
    if a.get("last_payment_amount"):
        Q.append((f"How much was my last payment on the {L} {t}?", [money(a["last_payment_amount"])]))
    if a.get("high_credit"):
        Q.append((f"What is the high credit on my {L} credit card?", [money(a["high_credit"])]))
    if a.get("reported_date"):
        Q.append((f"Till which date has {L} reported my {t}?", [date(a["reported_date"])]))
Q.append(("List all my closed accounts in a table with lender and closing date.", [{short(a["lender"]) for a in closed[:1]}, {short(a["lender"]) for a in closed[-1:]}]))
Q.append(("मेरा क्रेडिट स्कोर कितना है?", [{str(truth["score"])}]))
Q.append(("मेरे कितने लोन चालू हैं?", [{str(len([a for a in active if a["type"] != "Credit Card"]))}]))  # loans, not cards
Q.append(("Mere kitne credit card hain aur unki limit kitni hai?", [money(a["limit"]) for a in active if a["type"] == "Credit Card" and a.get("limit")][:2]))
Q.append(("Kya mera koi payment late hua hai?", [{"nahi", "no", "koi late", "0", "never", "kabhi nahi"}] if not [a for a in accts if (a.get("dpd_events") or 0) > 0] else [{"late"}]))
Q.append(("What is my credit card utilisation?", [{"%"}]))
big = max(active, key=lambda a: float(a.get("balance") or 0))
Q.append(("Which of my loans has the highest balance?", [{short(big["lender"]), big["lender"].title(), big["lender"]}]))
oldest = min((a for a in accts if a.get("opened")), key=lambda a: a["opened"])
Q.append(("Which is my oldest account and when was it opened?", [{short(oldest["lender"]), oldest["lender"].title()}, date(oldest["opened"])]))
emis = [int(a["emi"]) for a in active if a.get("emi") and a["type"] != "Credit Card"]
if emis:
    Q.append(("What is my total EMI per month as per the report?", [money(sum(emis))]))
late = [a for a in accts if (a.get("dpd_events") or 0) > 0]
Q.append(("Have I ever missed a payment on any account?", [{"no", "No", "not missed", "never", "zero", "0"}] if not late else [{short(late[0]["lender"])}]))
Q.append(("Which active accounts do I have? Give lender and type.", [{short(a["lender"]) for a in active[:1]}, {short(a["lender"]) for a in active[-1:]}]))

r = client.post("/api/m/web/guest") if CHANNEL == "web" else None
if r is not None and r.status_code == 201:
    H = {"Authorization": "Bearer " + r.json()["access_token"]}
else:
    r = client.post("/api/m/auth/signup", json={"email": "stress@example.com", "password": "Stress-2026-x", "first_name": "S", "accept_terms": True})
    H = {"Authorization": "Bearer " + r.json()["access_token"]}
client.post("/api/m/privacy/consents", headers=H, json={"purpose": "ai_chat", "granted": True})
up = client.post("/api/m/web/report", headers=H, files={"file": ("report.pdf", data, "application/pdf")}, data={"consent": "true"})
lines = [f"# Fikarta AI stress test ({CHANNEL})", "", f"Report: {truth['bureau']} {truth['report_date']}, score {truth['score']}, "
         f"{len(accts)} accounts. Upload: HTTP {up.status_code}", ""]
passed = 0
import time
ONLY = {int(x) for x in os.environ.get("STRESS_ONLY", "").split(",") if x.strip()}  # e.g. STRESS_ONLY=50,54 re-runs those
for i, (q, reqs) in enumerate(Q, 1):
    if ONLY and i not in ONLY:
        continue
    time.sleep(3.3)  # chat allows 20 questions a minute per user
    res = client.post("/api/m/chat", headers=H, json={"message": q, "channel": CHANNEL})
    ans = res.json().get("reply", res.text) if res.headers.get("content-type", "").startswith("application/json") else res.text
    flat = re.sub(r"(?<=\d),(?=\d)", "", ans)
    low, flat_low = ans.lower(), flat.lower()
    ok = all(any(tok.lower() in low or re.sub(r"(?<=\d),(?=\d)", "", tok).lower() in flat_low for tok in req) for req in reqs)
    passed += ok
    want = " AND ".join(" / ".join(sorted(req)[:3]) for req in reqs)
    lines += [f"### {i}. {'PASS' if ok else 'FAIL'}: {q}", f"- expected: {want}", f"- answer: {ans.strip()[:600]}", ""]
    print(f"{i:02d} {'PASS' if ok else 'FAIL'} {q}", flush=True)
lines.insert(3, f"**{passed} of {len(Q)} passed**\n")
open(OUT, "w", encoding="utf-8").write("\n".join(lines))
print(f"passed {passed}/{len(Q)}")
