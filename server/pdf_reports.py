"""Credit report PDFs -> the same full draft as bureau_formats (JSON).

1. CRIF High Mark "CONSUMER CREDIT REPORT" (B2C) PDFs: a dedicated reader for its labelled account blocks
   (Account Type / Credit Grantor / Credit Limit / InstlAmt/Freq / Interest Rate ...), the year x month payment grid,
   the score table, the primary account summary and the enquiry table.
2. Anything else with text: the CIBIL-style reader (mobile_api.parse_report_text), then an AI extractor that sees only
   the credit sections of the text with identifiers masked; every amount it returns must appear in the PDF text.
3. Image-only (scanned) PDFs have no text; the caller tells the user, since there is no OCR.

Identity (name, PAN, phone, email, address, full account numbers) never enters the draft.
"""
import datetime as dt
import json
import logging
import re
from typing import Any, Dict, List, Optional

log = logging.getLogger("fikarta.pdf")

_LABELS = ["Account Type:", "Credit Grantor:", "Account #:", "Lender Type:", "As on:", "Ownership:", "Disbursed Date:",
           "Disbd Amt/High Credit:", "Credit Limit:", "Last Payment Date:", "Current Balance:", "Cash Limit:", "Closed Date:",
           "Last Paid Amt:", "InstlAmt/Freq:", "Tenure (month):", "Overdue Amt:", "Write off Date:", "Account in Dispute",
           "Principal Writeoff Amt:", "Status:", "Income/Frq:", "Total Writeoff Amt:", "Settlement Amt:", "Interest Rate:",
           "Occupation:", "Payment History/Asset Classification:"]
_LABEL_RX = re.compile("|".join(re.escape(x) for x in sorted(_LABELS, key=len, reverse=True)))
_DISCLAIMER = re.compile(r"Disclaimer:.*?Confidential", re.S)
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def is_crif_pdf(text: str) -> bool:
    t = text or ""
    return ("CONSUMER CREDIT" in t.upper() and "CRIF" in t.upper() and "Credit Grantor:" in t and "Account Type:" in t)


def _money(v: str) -> Optional[str]:
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", (v or "").replace("₹", ""))
    if not m:
        return None
    try:
        return str(int(round(float(m.group(0).replace(",", "")))))
    except ValueError:
        return None


def _date(v: str) -> Optional[str]:
    m = re.search(r"(\d{2})[/-](\d{2})[/-](\d{4})", v or "")
    if not m:
        return None
    try:
        d = dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None
    return d.isoformat() if dt.date(1950, 1, 1) <= d <= dt.date.today() + dt.timedelta(days=1) else None


def _fields(block: str) -> Dict[str, str]:
    flat = re.sub(r"\s+", " ", block)
    out, hits = {}, list(_LABEL_RX.finditer(flat))
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(flat)
        out[m.group(0).rstrip(":").strip()] = flat[m.end():end].strip()
    return out


def _history(block: str) -> List[Dict[str, Any]]:
    """Year rows of 12 cells: '000/XXX' (days past due / asset class), 'XXX/STD', or '-' (not applicable)."""
    i = block.find("Payment History/Asset Classification")
    if i < 0:
        return []
    out = []
    for m in re.finditer(r"^\s*(20\d{2}|19\d{2})\s+(.+)$", block[i:], re.M):
        cells = m.group(2).split()
        if len(cells) < 12:
            continue
        for k, cell in enumerate(cells[:12]):
            if cell == "-":
                continue
            dpd_s, _, asset = cell.partition("/")
            dpd = int(dpd_s) if dpd_s.isdigit() else None
            out.append({"month": f"{m.group(1)}-{k + 1:02d}", "dpd": dpd, "asset": None if asset in ("", "XXX") else asset})
    out.sort(key=lambda h: h["month"], reverse=True)
    return out[:36]


def parse_crif_pdf(text: str) -> Dict[str, Any]:
    import surepass_crif as sp
    from bureau_formats import _late, _mask
    t = _DISCLAIMER.sub("\n", text)
    issues: List[Dict[str, str]] = []
    score = None
    m = re.search(r"PERFORM\s+CONSUMER[^\n]*?\b300-900\s+(\d{3})\b", t)
    if m and 300 <= int(m.group(1)) <= 900:
        score = int(m.group(1))
    elif re.search(r"PERFORM\s+CONSUMER[^\n]*?300-900\s+-1\b|NO SCORE", t, re.I):
        issues.append({"severity": "INFO", "code": "NO_SCORE", "message": "The bureau did not give a score on this report."})
    rdate = _date((re.search(r"Date of Issue:\s*([0-9/\-]+)", t) or [None, ""])[1])
    ref = (re.search(r"CHM Ref #:\s*([A-Z0-9-]+)", t) or [None, None])[1]

    starts = [mm for mm in re.finditer(r"(?m)^\s*(?:(Active|Closed|Written[ -]?Off|Settled|Suit Filed|Restructured)\s*\n\s*)?(\d{1,3})\s+Account Type:", t)]
    accounts = []
    for i, mm in enumerate(starts):
        block = t[mm.start(): starts[i + 1].start() if i + 1 < len(starts) else len(t)]
        cut = re.search(r"\n\s*(Inquiries in last|Appendix|Additional Summary)\b", block)
        if cut:
            block = block[:cut.start()]
        f = _fields(block)
        raw_type = f.get("Account Type", "").strip()
        typ = sp._type(raw_type)
        card = typ == "Credit Card"
        status_raw = f.get("Status", "") or (mm.group(1) or "")
        wo = _money(f.get("Total Writeoff Amt", ""))
        status = sp._status(status_raw, None if wo in (None, "0") else int(wo))
        emi_raw = f.get("InstlAmt/Freq", "")
        tenure = re.search(r"\d+", f.get("Tenure (month)", "") or "")
        rate = re.search(r"(\d+(?:\.\d+)?)\s*%", f.get("Interest Rate", "") or "")
        hist = _history(block)
        high = _money(f.get("Disbd Amt/High Credit", ""))
        limit = _money(f.get("Credit Limit", ""))
        accounts.append({
            "lender": (f.get("Credit Grantor") or "Lender not named in report").strip()[:80],
            "type": typ, "raw_type": raw_type[:80] or None, "status": status, "raw_status": status_raw.strip()[:40] or None,
            "account_no": _mask(re.sub(r"\s", "", f.get("Account #", ""))),
            "sanctioned": None if card else high, "limit": (limit or high) if card else None,
            "balance": _money(f.get("Current Balance", "")), "overdue": _money(f.get("Overdue Amt", "")),
            "opened": _date(f.get("Disbursed Date", "")),
            "tenure_months": int(tenure.group(0)) if tenure and 0 < int(tenure.group(0)) <= 480 else None,
            "dpd_events": _late(hist),
            "emi": _money(emi_raw.split("/")[0]) if emi_raw else None,
            "interest_rate": (rate.group(1) if rate and 0 < float(rate.group(1)) < 100 else None),
            "last_payment_date": _date(f.get("Last Payment Date", "")),
            "last_payment_amount": _money(f.get("Last Paid Amt", "")),
            "reported_date": _date(f.get("As on", "")), "closed_date": _date(f.get("Closed Date", "")),
            "written_off_amount": wo, "settlement_amount": _money(f.get("Settlement Amt", "")),
            "ownership": f.get("Ownership", "").strip().title() or None, "lender_type": f.get("Lender Type", "").strip() or None,
            "suit_filed": None, "payment_history": hist,
            # every remaining field the report prints, so questions about them can be answered from the report
            "cash_limit": _money(f.get("Cash Limit", "")) if card else None,
            "high_credit": high if card else None,
            "installment_frequency": (emi_raw.split("/")[1].strip() if "/" in emi_raw else None) or None,
            "principal_writeoff_amount": _money(f.get("Principal Writeoff Amt", "")),
            "write_off_date": _date(f.get("Write off Date", "")),
            "in_dispute": (f.get("Account in Dispute", "").strip() or None),
            "occupation_reported": (f.get("Occupation", "").strip().title() or None),
        })

    enquiries = []
    em = re.search(r"Inquiries in last 2 years(.*?)(?:\n\s*Appendix|\Z)", t, re.S)
    if em:
        for row in em.group(1).split("\n"):
            d = re.search(r"(\d{2}/\d{2}/\d{4})", row)
            if not d or "N/A" in row:
                continue
            lender = row[:d.start()].strip()
            rest = row[d.end():].strip()
            amt = re.search(r"₹\s*([\d,]+(?:\.\d+)?)", rest)
            enquiries.append({"lender": (re.sub(r"\s+(PRB|NBF|PUB|FRB|HFC|SFB|COP|MFI|NAB|OTH)$", "", lender) or "Lender not named")[:80],
                              "purpose": (rest[:amt.start()] if amt else rest).strip()[:60] or "Not stated",
                              "date": _date(d.group(1)), "amount": _money(amt.group(1)) if amt else None, "kind": "credit"})
        enquiries = [e for e in enquiries if e["date"]]

    summary = {}
    sm = re.search(r"Primary Account Summary.*?Overdue\s*\n\s*([\d ]+?)\s*(₹[^\n]+)", t, re.S)
    if sm:
        counts = sm.group(1).split()
        amts = re.findall(r"₹\s*([\d,]+(?:\.\d+)?)", sm.group(2))
        keys_c = ["accounts_total", "accounts_active", "accounts_overdue", "accounts_secured", "accounts_unsecured", "accounts_untagged"]
        keys_a = ["outstanding_total", "outstanding_secured", "outstanding_unsecured", "sanctioned_total", "disbursed_total", "overdue_total"]
        summary.update({k: int(v) for k, v in zip(keys_c, counts) if v.isdigit()})
        summary.update({k: _money(v) for k, v in zip(keys_a, amts)})
    gm = re.search(r"NUM-GRANTORS\s+NUM-GRANTORS-ACTIVE\s+NUM-GRANTORS-DELINQ\s+NUM-GRANTORS-PRIMARY\s*\n\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", t)
    if gm:
        summary.update({"lenders_total": int(gm.group(1)), "lenders_active": int(gm.group(2)), "lenders_delinquent": int(gm.group(3)),
                        "lenders_primary": int(gm.group(4))})
    employment_history = []
    eh = re.search(r"Employment Details\s*\nOccupation First Reported Last Reported Type Source Indicator\s*\n(.*?)(?:\n\s*Disclaimer|\Z)", t, re.S)
    if eh:
        for line in eh.group(1).split("\n"):
            mm2 = re.match(r"\s*([A-Z][A-Z /]+?)\s+(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\s+(.+?)\s+([A-Z]{3})\s*$", line)
            if mm2:
                employment_history.append({"occupation": mm2.group(1).title(), "first_reported": _date(mm2.group(2)),
                                           "last_reported": _date(mm2.group(3)), "account_type": mm2.group(4).strip(), "lender_type": mm2.group(5)})
    occs = [o for o in (_fields(m2.group(0)).get("Occupation", "") for m2 in re.finditer(r"Occupation:[^\n]*", t))]
    occ = next((o for o in occs if o and o.strip().lower() not in ("others", "other", "na", "-")), None)
    inc = re.search(r"Income/Frq:\s*₹\s*([\d,]+)\s*(Monthly|Annual|Yearly)?", t)
    profile = {"employment_history": employment_history or None,
               "employment": occ.strip().title() if occ else None,
               "stated_income": _money(inc.group(1)) if inc else None,
               "income_frequency": (inc.group(2) or "").title() or None if inc else None}
    if not accounts:
        issues.append({"severity": "WARNING", "code": "NO_ACCOUNTS_READ", "message": "No accounts could be read from this PDF."})
    grade = re.search(r"PERFORM\s+CONSUMER\s+([\d.]+)\s+300-900\s+\d{3}\s+([A-Z][A-Z+-]?)\b", t)
    if grade:
        summary["score_version"] = grade.group(1)
        summary["score_grade"] = grade.group(2)
    return {"source": "upload", "bureau": "CRIF High Mark", "score": score, "score_model": "CRIF PERFORM Consumer",
            "report_date": rdate or dt.date.today().isoformat(), "report_id": ref, "accounts": accounts, "enquiries": enquiries,
            "profile": profile, "bureau_summary": summary, "score_factors": [], "issues": issues,
            "parse_status": "crif_pdf"}


# ------------------------------------------------------------------ AI fallback for other layouts
_ID_SECTION = re.compile(r"(personal\s+info|inquiry\s+input|contact\s+info|address(es)?\b|email\s+variations|phone\s+variations|"
                         r"name\s+variations|id(entification)?\s+variations|date of birth)", re.I)


def _credit_text(text: str, limit: int = 14000) -> str:
    """The credit part of a report: identity sections dropped, identifiers masked, length capped."""
    import user_rag
    keep, skip = [], False
    for line in text.split("\n"):
        if _ID_SECTION.search(line):
            skip = True
        if re.search(r"account|credit grantor|member name|lender|score|enquir|inquir|summary", line, re.I) and not _ID_SECTION.search(line):
            skip = False
        if not skip:
            keep.append(line)
    t = user_rag.scrub("\n".join(keep))
    return re.sub(r"[ \t]+", " ", t)[:limit]


def ai_extract(text: str) -> Optional[Dict[str, Any]]:
    """Last resort for unknown PDF layouts. Only amounts that appear in the PDF text are kept."""
    import ai_assistant
    credit = _credit_text(text)
    if len(credit) < 200:
        return None
    system = ("You read Indian credit bureau reports (CIBIL, Experian, CRIF, Equifax). Extract ONLY what the text states; never guess. "
              'Reply as JSON: {"bureau": "...", "score": 0, "report_date": "YYYY-MM-DD", "accounts": [{"lender": "...", "type": "...", '
              '"status": "Active|Closed|Settled|Written-Off|Suit Filed", "sanctioned": "", "limit": "", "balance": "", "overdue": "", '
              '"emi": "", "interest_rate": "", "opened": "YYYY-MM-DD", "closed_date": "YYYY-MM-DD", "late_months": 0}], '
              '"enquiries": [{"lender": "...", "purpose": "...", "date": "YYYY-MM-DD", "amount": ""}]}. Use null for anything not stated. '
              "Amounts as plain rupee numbers.")
    out = ai_assistant._groq_json(system, credit, 3500)
    if not isinstance(out, dict) or not isinstance(out.get("accounts"), list):
        return None
    nums = {n.replace(",", "") for n in re.findall(r"\d[\d,]*", text)}

    def money(v):
        s = re.sub(r"[^\d.]", "", str(v or ""))
        if not s:
            return None
        n = str(int(round(float(s))))
        return n if n in nums or n == "0" else None  # an amount not in the PDF is dropped, never shown

    import surepass_crif as sp
    accts = []
    for a in out["accounts"][:80]:
        if not isinstance(a, dict) or not str(a.get("lender") or "").strip():
            continue
        typ = sp._type(str(a.get("type") or ""))
        st = str(a.get("status") or "Unknown")
        accts.append({"lender": str(a["lender"])[:80], "type": typ, "raw_type": str(a.get("type") or "")[:80] or None,
                      "status": st if st in ("Active", "Closed", "Settled", "Written-Off", "Suit Filed") else "Unknown",
                      "sanctioned": None if typ == "Credit Card" else money(a.get("sanctioned")),
                      "limit": money(a.get("limit")) if typ == "Credit Card" else None,
                      "balance": money(a.get("balance")), "overdue": money(a.get("overdue")), "emi": money(a.get("emi")),
                      "interest_rate": str(a.get("interest_rate")) if a.get("interest_rate") not in (None, "") else None,
                      "opened": _date_iso(a.get("opened")), "closed_date": _date_iso(a.get("closed_date")),
                      "dpd_events": a.get("late_months") if isinstance(a.get("late_months"), int) else None})
    score = out.get("score") if isinstance(out.get("score"), int) and 300 <= out["score"] <= 900 and str(out["score"]) in nums else None
    enq = [{"lender": str(e.get("lender"))[:80], "purpose": str(e.get("purpose") or "Not stated")[:60], "date": _date_iso(e.get("date")),
            "amount": money(e.get("amount")), "kind": "credit"} for e in (out.get("enquiries") or []) if isinstance(e, dict) and e.get("lender")]
    return {"source": "upload", "bureau": str(out.get("bureau") or "Credit bureau")[:40], "score": score,
            "report_date": _date_iso(out.get("report_date")) or dt.date.today().isoformat(), "accounts": accts,
            "enquiries": [e for e in enq if e["date"]], "issues": [{"severity": "INFO", "code": "AI_READ",
                                                                   "message": "This PDF layout was read with AI assistance; please check the accounts."}],
            "parse_status": "ai_pdf"}


def _date_iso(v) -> Optional[str]:
    s = str(v or "").strip()
    try:
        d = dt.date.fromisoformat(s[:10])
    except ValueError:
        return _date(s)
    return d.isoformat() if dt.date(1950, 1, 1) <= d <= dt.date.today() + dt.timedelta(days=1) else None
