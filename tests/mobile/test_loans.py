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
