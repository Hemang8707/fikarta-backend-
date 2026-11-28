"""CRIF consumer-report PDF text (synthetic, same layout as the bureau's PDF) -> full draft, no identifiers."""
import json
import re

import pdf_reports

SAMPLE = """CONSUMER CREDIT™ REPORTFor TEST  PERSON CHM Ref #: B2C-000000TEST000001
Date of Request: 08-09-2026
Date of Issue: 08-09-2026
Inquiry Input Information
Name:  Test  Person
ID(s):  TESTP1234T
Phone Numbers:  9000012345
Email ID(s):  test.person@example.com
CRIF Credit Score
SCORE NAME RANGE SCORE DESCRIPTION
PERFORM CONSUMER 2.2 300-900 812 A
Primary Account Summary Tip: Only ACTIVE accounts consider Current Balance & Disbursed Amount, and all amounts are in INR.
Total
Amount
Overdue
3 2 0 1 2 0 ₹ 1,05,000.00 ₹ 1,00,000.00 ₹ 5,000.00 ₹ 3,50,000.00 ₹ 3,50,000.00 ₹ 0.00
Personal Info Variations
Name Variations First Reported Last Reported Type Source Indicator
TEST PERSON 29/10/2020 05/09/2026 Credit Card PRB
Account InformationActive
1 Account Type: Credit Card Credit Grantor: TEST BANK LTD Account #: 0000000017041111 Lender Type: PRB As on: 31/08/2026
 Ownership: Individual Disbursed Date: 26/07/2020 Disbd Amt/High Credit: ₹ 30,000
 Credit Limit: ₹ 50,000 Last Payment Date: 05/08/2026 Current Balance: ₹ 5,000
 Cash Limit: ₹ 5,000 Closed Date: Last Paid Amt:
 InstlAmt/Freq: Tenure (month): Overdue Amt: ₹ 0
 Write off Date: Account in Dispute Principal Writeoff Amt:
 Status: Active Income/Frq: Total Writeoff Amt: ₹ 0
 Settlement Amt: Interest Rate: %
 Occupation:
Payment History/Asset Classification:
 Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec
2026 000/XXX 000/XXX 030/SMA 000/XXX 000/XXX 000/XXX 000/XXX 000/XXX - - - -
Active
2 Account Type: Auto Loan
(Personal)
Credit Grantor: TEST MOTOR FINANCE
LIMITED
Account #: LAJAI00052492222 Lender Type: NBF As on: 31/08/2026
 Ownership: Individual Disbursed Date: 16/06/2026 Disbd Amt/High Credit: ₹ 3,00,000
 Credit Limit: Last Payment Date: 05/08/2026 Current Balance: ₹ 1,00,000
 Cash Limit: Closed Date: Last Paid Amt: ₹ 9,000
 InstlAmt/Freq: ₹ 9,000/Monthly Tenure (month): 36 Overdue Amt: ₹ 0
 Write off Date: Account in Dispute Principal Writeoff Amt:
 Status: Active Income/Frq: ₹ 60,000 Monthly Total Writeoff Amt: ₹ 0
 Settlement Amt: Interest Rate: 10.5%
 Occupation: Salaried
Payment History/Asset Classification:
 Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec
2026 - - - - - 000/XXX 000/XXX 000/XXX - - - -
Disclaimer: This document is prepared based on the data submitted by member institutions. Confidential
 Closed
3 Account Type: Personal Loan Credit Grantor: TEST FIN Account #: 1234 Lender Type: NBF As on: 28/02/2023
 Ownership: Individual Disbursed Date: 07/01/2022 Disbd Amt/High Credit: ₹ 50,000
 Credit Limit: Last Payment Date: Current Balance: ₹ 0
 Cash Limit: Closed Date: 01/02/2023 Last Paid Amt: ₹ 0
 InstlAmt/Freq: Tenure (month): 12 Overdue Amt: ₹ 0
 Write off Date: Account in Dispute Principal Writeoff Amt:
 Status: Closed Income/Frq: Total Writeoff Amt: ₹ 0
 Settlement Amt: Interest Rate: 0.0%
 Occupation:
Payment History/Asset Classification:
 Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec
2023 000/XXX 000/XXX - - - - - - - - - -
Inquiries in last 2 years
Credit Grantor Type Date of Inquiry Account Type Amount Remark
TEST NBFC NBF 12/03/2026 Personal Loan ₹ 2,00,000
Appendix
Section Code Description
"""


def test_crif_pdf_text_becomes_a_full_draft():
    assert pdf_reports.is_crif_pdf(SAMPLE)
    d = pdf_reports.parse_crif_pdf(SAMPLE)
    assert d["bureau"] == "CRIF High Mark" and d["score"] == 812 and d["report_date"] == "2026-09-08"
    card, car, closed = d["accounts"]
    assert (card["type"], card["status"], card["limit"], card["balance"], card["dpd_events"]) == ("Credit Card", "Active", "50000", "5000", 1)
    assert card["payment_history"][0]["month"] == "2026-08" and any(h["dpd"] == 30 for h in card["payment_history"])
    assert (car["type"], car["lender"], car["emi"], car["interest_rate"], car["tenure_months"]) == ("Car Loan", "TEST MOTOR FINANCE LIMITED", "9000", "10.5", 36)
    assert (closed["status"], closed["closed_date"]) == ("Closed", "2023-02-01")
    assert d["bureau_summary"]["outstanding_total"] == "105000" and d["bureau_summary"]["accounts_active"] == 2
    assert d["enquiries"] == [{"lender": "TEST NBFC", "purpose": "Personal Loan", "date": "2026-03-12", "amount": "200000", "kind": "credit"}]
    assert d["profile"]["employment"] == "Salaried" and d["profile"]["stated_income"] == "60000"
    blob = json.dumps(d)
    for ident in ("TESTP1234T", "9000012345", "test.person@example.com", "0000000017041111", "TEST PERSON"):
        assert ident not in blob, ident


def test_ai_fallback_drops_amounts_not_in_the_pdf(monkeypatch):
    import ai_assistant
    monkeypatch.setattr(ai_assistant, "_groq_json", lambda *a, **k: {"bureau": "Experian", "score": 745, "accounts": [
        {"lender": "ABC Bank", "type": "Personal Loan", "status": "Active", "balance": "45000", "emi": "99999"}], "enquiries": []})
    text = "Experian Credit Report\nScore 745\nAccount summary\nLender: ABC Bank Personal Loan Active Balance Rs 45,000\n" * 5
    d = pdf_reports.ai_extract(text)
    assert d["score"] == 745 and d["accounts"][0]["balance"] == "45000" and d["accounts"][0]["emi"] is None  # 99999 is not in the PDF
    assert re.search(r"AI", d["issues"][0]["message"])
