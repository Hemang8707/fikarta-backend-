"""Loan advisor: budget maths, offer matching, purpose-aware advice, bank statements, chat flow, web-to-app tracking."""
import json

import pytest

import bank_statement
import eligibility as el
from conftest import signup

OFFERS = [
    {"lender": "Alpha Bank", "slug": "alpha-bank", "type": "Private bank", "product": "personal_loan", "rate_min": 10.0, "rate_max": 20.0,
     "amount_min": 50000, "amount_max": 2000000, "tenure_min_m": 12, "tenure_max_m": 60, "min_score": 700, "max_foir": None,
     "source_url": "https://www.alphabank.example/personal-loan", "domain": "alphabank.example", "checked_on": "2026-11-28"},
    {"lender": "Beta Finance", "slug": "beta-finance", "type": "NBFC", "product": "personal_loan", "rate_min": 14.0, "rate_max": 30.0,
     "amount_min": 10000, "amount_max": 500000, "tenure_min_m": 6, "tenure_max_m": 36, "min_score": 780, "max_foir": 60,
     "source_url": "https://beta.example/pl", "domain": "beta.example", "checked_on": "2026-11-28"},
]


def rep(score=760, emi=30000):
    return {"score": score, "bureau": "CRIF", "report_date": "2026-11-20", "enquiries_6m": 1, "utilisation": 20,
            "accounts": [{"lender": "HDFC Bank", "type": "Personal Loan", "status": "Active", "emi": emi, "balance": 400000}]}


def test_budget_matches_the_users_formula():
    # income 1,00,000 - current EMIs 30,000 - living costs 20,000 = 50,000 left; 10% buffer kept free -> new EMI up to 40,000
    b = el.budget(rep(), {"monthly_income": "100000", "monthly_expenses": "20000"})
    assert (b["left_before_loan"], b["buffer"], b["max_new_emi"]) == (50000, 10000, 40000)


def test_offer_shows_money_left_after_the_new_emi():
    told = {"monthly_income": "100000", "monthly_expenses": "20000", "employment_type": "salaried", "loan_amount_needed": "500000"}
    res = el.match("personal_loan", rep(), told, offers=OFFERS)
    a = next(o for o in res["offers"] if o["slug"] == "alpha-bank")
    assert a["emi_from"] == el.emi(500000, 10.0, 60)
    assert a["left_after"] == 50000 - a["emi_from"]


def test_score_below_the_published_minimum_is_not_eligible():
    res = el.match("personal_loan", rep(score=760), {"monthly_income": "100000", "monthly_expenses": "20000"}, offers=OFFERS)
    beta = next(o for o in res["offers"] if o["slug"] == "beta-finance")
    assert beta["chance"] == "Not eligible" and "780" in beta["reasons"][0]


def test_max_amount_uses_the_smaller_of_lender_limit_and_real_budget():
    # FOIR 50% (assumed) allows 50,000 - 30,000 = 20,000 EMI; the budget allows 40,000; the lender limit wins
    res = el.match("personal_loan", rep(), {"monthly_income": "100000", "monthly_expenses": "20000"}, offers=OFFERS)
    a = next(o for o in res["offers"] if o["slug"] == "alpha-bank")
    assert a["up_to"] == el.principal_for(20000, 10.0, 60) and a["foir_published"] is False


def test_tight_budget_travel_means_wait_essential_means_borrow_carefully():
    told = {"monthly_income": "50000", "monthly_expenses": "25000", "loan_urgency": "flexible"}
    assert el.match("personal_loan", rep(emi=20000), {**told, "loan_purpose": "travel"}, offers=OFFERS)["advice"]["verdict"] == "wait_and_save"
    assert el.match("personal_loan", rep(emi=20000), {**told, "loan_purpose": "medical"}, offers=OFFERS)["advice"]["verdict"] == "borrow_carefully"


def test_intent_and_purpose_detection():
    assert el.detect_loan_intent("Mujhe construction k liye loan chaiye") == "home_loan"
    assert el.detect_loan_intent("I want a personal loan") == "personal_loan"
    assert el.detect_loan_intent("what is my score") is None
    assert el.detect_purpose("shaadi ke liye") == "marriage"


def test_offer_rows_are_validated():
    assert el.validate_row(OFFERS[0]) == []
    bad = {**OFFERS[0], "source_url": "https://someblog.example/x"}
    assert "source is not the lender's own site" in el.validate_row(bad)
    assert el.validate_row({**OFFERS[0], "rate_min": 25, "rate_max": 12})


def test_real_offers_file_is_valid():
    rows = json.loads(el.DATA.read_text(encoding="utf-8"))
    problems = {f"{r.get('lender')} {r.get('product')}": el.validate_row(r) for r in rows}
    assert not {k: v for k, v in problems.items() if v}, problems
    keys = [(r["slug"], r["product"]) for r in rows]
    assert len(keys) == len(set(keys)), "duplicate lender/product rows"


STATEMENT = """HDFC BANK LTD   Statement of account
Account No : XXXXXXXX4821
Opening Balance 10,000.00
01/09/26 SALARY SEP ACME LTD 60,000.00 70,000.00
05/09/26 NACH DR BAJAJ FIN EMI 8,000.00 62,000.00
10/09/26 UPI SWIGGY 1,200.00 60,800.00
01/10/26 SALARY OCT ACME LTD 60,000.00 1,20,800.00
05/10/26 NACH DR BAJAJ FIN EMI 8,000.00 1,12,800.00
12/10/26 UPI RENT 20,000.00 92,800.00
01/11/26 SALARY NOV ACME LTD 60,000.00 1,52,800.00
05/11/26 NACH DR BAJAJ FIN EMI 8,000.00 1,44,800.00
"""


def test_statement_reconciles_and_finds_salary_and_emi():
    s = bank_statement.summarise(bank_statement.parse(STATEMENT))
    assert s["bank"] == "HDFC Bank" and s["account_last4"] == "4821"
    assert s["reconciled_pct"] == 100.0 and s["transactions"] == 8
    assert s["monthly_salary"] == 60000
    assert s["emi_debits"] == [{"label": "NACH DR BAJAJ FIN EMI", "monthly": 8000, "months": 3}]


def test_statement_with_wrong_balances_is_refused():
    broken = STATEMENT.replace("62,000.00", "61,000.00").replace("60,800.00", "59,000.00").replace("1,12,800.00", "1,10,000.00")
    with pytest.raises(bank_statement.StatementError) as e:
        bank_statement.parse(broken)
    assert e.value.code == "unreconciled"


def test_chat_asks_step_by_step_then_shows_offers(client, monkeypatch):
    monkeypatch.setattr(el, "load_offers", lambda path=el.DATA: OFFERS)
    _, h, _ = signup(client, ai=True)
    assert client.post("/api/m/credit/report", headers=h, json={"bureau": "CRIF", "score": 790, "accounts": []}).status_code == 201
    r = client.post("/api/m/chat", headers=h, json={"message": "I need a personal loan for my sister's wedding"}).json()
    assert r["action"]["type"] == "ask" and r["action"]["field"] == "loan_urgency"  # purpose was understood from the message
    for field, value in (("loan_urgency", "month"), ("employment_type", "salaried"), ("monthly_income", "100000")):
        r = client.post("/api/m/loans/answer", headers=h, json={"field": field, "value": value, "product": "personal_loan"}).json()
    assert r["action"]["field"] == "monthly_expenses" and r["action"]["alt"]["type"] == "upload_statement"
    r = client.post("/api/m/chat", headers=h, json={"message": "around 20k"}).json()  # typed answer to the pending question
    assert r["action"]["type"] == "offers"
    assert r["action"]["basis"]["budget"]["left_before_loan"] == 80000
    assert r["action"]["sources"][0]["label"] == "Your CRIF report"
    hist = client.get("/api/m/chat", headers=h).json()
    assert hist[-1]["action"]["type"] == "offers"  # cards come back when the chat is reopened


def test_web_chat_sends_loan_requests_to_the_app(client):
    _, h, _ = signup(client, ai=True)
    client.post("/api/m/credit/report", headers=h, json={"bureau": "CRIF", "score": 790, "accounts": []})
    r = client.post("/api/m/chat", headers=h, json={"message": "I want a personal loan", "channel": "web"}).json()
    assert r["action"]["type"] == "get_app"


def test_website_user_signing_in_on_the_app_is_a_conversion(client, monkeypatch):
    import mobile_api
    r = client.post("/api/m/auth/signup", json={"email": "webby@example.com", "password": "Fikarta2026x", "first_name": "W",
                                                 "accept_terms": True, "origin": "web"})
    tok = {"Authorization": "Bearer " + r.json()["access_token"]}
    client.get("/api/m/me", headers=tok)  # website request: no app header
    c = mobile_api.db()
    assert c.execute("SELECT app_converted_at FROM users WHERE email='webby@example.com'").fetchone()[0] is None
    client.get("/api/m/me", headers={**tok, "X-Fikarta-Client": "app/1.0.0"})
    assert c.execute("SELECT app_converted_at FROM users WHERE email='webby@example.com'").fetchone()[0] is not None
    c.close()
    monkeypatch.setenv("ADMIN_TOKEN", "k" * 32)
    s = client.get("/api/v1/admin/channels", headers={"X-Admin-Token": "k" * 32}).json()
    assert s["web_to_app"] >= 1
    assert client.get("/api/v1/admin/channels").status_code == 404


def test_statement_upload_needs_consent(client):
    _, h, _ = signup(client)
    r = client.post("/api/m/statements/upload", headers=h, files={"file": ("s.pdf", b"%PDF-1.4 x", "application/pdf")})
    assert r.status_code == 403


def _statement_pdf(password=None):
    """A realistic statement PDF: Date | Narration | Ref | Value date | Withdrawal | Deposit | Balance."""
    import io
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from reportlab.lib import pdfencrypt
    buf = io.BytesIO()
    enc = pdfencrypt.StandardEncryption(password, canPrint=1) if password else None
    c = canvas.Canvas(buf, pagesize=A4, encrypt=enc)
    y = 800
    for line in ("HDFC BANK LTD", "Statement of account", "Account No : 50100234564821", "Opening Balance 25,000.00"):
        c.drawString(40, y, line)
        y -= 16
    bal = 25000.00
    rows = []
    for m in (8, 9, 10):
        rows += [(f"01/{m:02d}/26", "SALARY ACME TECH PVT LTD", "000000412233", None, 75000.00),
                 (f"05/{m:02d}/26", "ACH D- HDB FIN EMI 11223", "000000998877", 12500.00, None),
                 (f"09/{m:02d}/26", "UPI-RENT-LANDLORD", "000000554433", 18000.00, None),
                 (f"18/{m:02d}/26", "POS GROCERY MART", "000000101010", 4210.50, None)]
    for d, narr, ref, wd, dep in rows:
        bal = round(bal - (wd or 0) + (dep or 0), 2)
        c.drawString(40, y, d)
        c.drawString(100, y, narr)
        c.drawString(290, y, ref)
        c.drawString(370, y, d)
        if wd:
            c.drawRightString(470, y, f"{wd:,.2f}")
        if dep:
            c.drawRightString(530, y, f"{dep:,.2f}")
        c.drawRightString(590, y, f"{bal:,.2f}")
        y -= 16
    c.save()
    return buf.getvalue()


def test_statement_pdf_end_to_end(client):
    _, h, _ = signup(client)
    assert client.post("/api/m/privacy/consents", headers=h, json={"purpose": "bank_statement", "granted": True}).status_code == 200
    r = client.post("/api/m/statements/upload", headers=h, files={"file": ("st.pdf", _statement_pdf(), "application/pdf")})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["bank"] == "HDFC Bank" and s["account_last4"] == "4821" and s["reconciled_pct"] == 100.0
    assert s["monthly_salary"] == 75000 and s["emi_total"] == 12500 and s["months"] == 3
    assert "50100234564821" not in json.dumps(s)  # the full account number is never kept
    assert client.get("/api/m/statements/latest", headers=h).json()["monthly_salary"] == 75000
    assert client.delete("/api/m/statements", headers=h).json()["deleted"] == 1


def test_password_protected_statement(client):
    _, h, _ = signup(client)
    client.post("/api/m/privacy/consents", headers=h, json={"purpose": "bank_statement", "granted": True})
    pdf = _statement_pdf(password="DOB0101")
    r = client.post("/api/m/statements/upload", headers=h, files={"file": ("st.pdf", pdf, "application/pdf")})
    assert r.status_code == 422 and r.json()["detail"] == "password_required"
    r = client.post("/api/m/statements/upload", headers=h, files={"file": ("st.pdf", pdf, "application/pdf")}, data={"password": "DOB0101"})
    assert r.status_code == 200 and r.json()["monthly_salary"] == 75000


def test_statement_drives_the_budget(client, monkeypatch):
    monkeypatch.setattr(el, "load_offers", lambda path=el.DATA: OFFERS)
    _, h, _ = signup(client, ai=True)
    client.post("/api/m/privacy/consents", headers=h, json={"purpose": "bank_statement", "granted": True})
    client.post("/api/m/credit/report", headers=h, json={"bureau": "CRIF", "score": 790, "accounts": []})
    client.post("/api/m/statements/upload", headers=h, files={"file": ("st.pdf", _statement_pdf(), "application/pdf")})
    for field, value in (("loan_purpose", "medical"), ("loan_urgency", "now"), ("employment_type", "salaried")):
        r = client.post("/api/m/loans/answer", headers=h, json={"field": field, "value": value, "product": "personal_loan"}).json()
    assert r["action"]["type"] == "offers"  # income and living costs came from the statement: no more questions
    b = r["action"]["basis"]["budget"]
    assert b["income"] == 75000 and b["income_source"].startswith("salary credits")
    # spending per month = 12,500 + 18,000 + 4,210 (int of 4210.50) = 34,710; minus EMI 12,500 = 22,210 living costs
    assert b["expenses"] == 22210
    assert any(s["kind"] == "statement" for s in r["action"]["sources"])


def test_apply_records_the_application_and_links_to_the_lender(client, monkeypatch):
    monkeypatch.setattr(el, "load_offers", lambda path=el.DATA: OFFERS)
    _, h, _ = signup(client, ai=True)
    r = client.post("/api/m/loans/apply", headers=h, json={"slug": "alpha-bank", "product": "personal_loan", "amount": 300000})
    assert r.status_code == 200
    a = r.json()["action"]
    assert a["type"] == "application" and a["url"] == OFFERS[0]["source_url"] and a["status"] == "started"
    apps = client.get("/api/m/loans/applications", headers=h).json()
    assert apps[0]["lender"] == "Alpha Bank" and apps[0]["amount"] == 300000
    assert client.put(f"/api/m/loans/applications/{apps[0]['id']}", headers=h, json={"status": "approved"}).json()["status"] == "approved"
    assert client.put(f"/api/m/loans/applications/{apps[0]['id']}", headers=h, json={"status": "hacked"}).status_code == 422
    assert client.post("/api/m/loans/apply", headers=h, json={"slug": "nobody", "product": "personal_loan"}).status_code == 404
    assert client.get("/api/m/chat", headers=h).json()[-1]["action"]["type"] == "application"


SPEND_STATEMENT = """HDFC BANK LTD   Statement of account
Account No : XXXXXXXX4821
Opening Balance 50,000.00
01/09/26 SALARY SEP ACME LTD 60,000.00 1,10,000.00
03/09/26 POS LIVING LIQUIDZ WINES 2,350.00 1,07,650.00
07/09/26 UPI-SWIGGY-swiggy@icici 650.00 1,07,000.00
10/09/26 SIP ZERODHA MF 5,000.00 1,02,000.00
14/09/26 POS SAI WINE SHOP 1,200.00 1,00,800.00
01/10/26 SALARY OCT ACME LTD 60,000.00 1,60,800.00
04/10/26 POS LIVING LIQUIDZ WINES 3,100.00 1,57,700.00
10/10/26 SIP ZERODHA MF 5,000.00 1,52,700.00
"""


def test_spending_questions_are_answered_exactly_from_the_statement():
    import statement_qa
    s = bank_statement.summarise(bank_statement.parse(SPEND_STATEMENT))
    cats = {t["narration"][:20]: t["category"] for t in s["tx"]}
    assert cats["POS LIVING LIQUIDZ W"] == "liquor" and cats["POS SAI WINE SHOP"] == "liquor" and cats["SIP ZERODHA MF"] == "investment"
    assert "[upi]" in next(t["narration"] for t in s["tx"] if "SWIGGY" in t["narration"])  # UPI handle masked
    a = statement_qa.answer("How much did I spend on liquor?", s)
    assert "₹6,650" in a and "3 transactions" in a  # 2,350 + 1,200 + 3,100
    a = statement_qa.answer("alcohol pe kitna kharcha hua in October?", s)
    assert "₹3,100" in a and "Oct 2026" in a
    a = statement_qa.answer("How much did I invest?", s)
    assert "₹10,000" in a
    a = statement_qa.answer("Show my money flow", s)
    assert "Money in: **₹1,20,000**" in a and "Liquor and bars" in a


def test_money_question_without_statement_asks_for_upload_and_web_goes_to_app(client):
    _, h, _ = signup(client, ai=True)
    r = client.post("/api/m/chat", headers=h, json={"message": "How much did I spend on liquor last month?"}).json()
    assert r["action"]["type"] == "upload_statement" and "bank statement" in r["reply"]
    r = client.post("/api/m/chat", headers=h, json={"message": "How much did I spend on liquor last month?", "channel": "web"}).json()
    assert r["action"]["type"] == "get_app"
