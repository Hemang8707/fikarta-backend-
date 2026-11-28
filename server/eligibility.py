"""Loan eligibility from the user's own data only.

Inputs (nothing else):
  * the user's latest bureau report (score, open loans, EMIs, late payments, enquiries),
  * details the user told Fikarta (income, work, amount wanted, EMIs the report does not show),
  * a bank-statement summary if the user uploaded one (verified income and EMIs),
  * the lender offers table (data/lender_offers.json): each row is a lender's PUBLISHED terms with its official source
    link and the date it was checked. Fields the lender does not publish are null and are never guessed.

Every number is computed here, exactly, in Python. The AI model never computes or invents an offer.

Approval chance is a guide from the published criteria, never a promise: the lender decides.
"""
from __future__ import annotations

import json
import math
import pathlib
import re
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

DATA = pathlib.Path(__file__).with_name("data") / "lender_offers.json"

PRODUCTS: Dict[str, Dict[str, Any]] = {
    "personal_loan": {"label": "Personal loan", "hi": "पर्सनल लोन", "secured": False, "default_tenure": 60},
    "home_loan": {"label": "Home loan", "hi": "होम लोन", "secured": True, "default_tenure": 240},
    "loan_against_property": {"label": "Loan against property", "hi": "प्रॉपर्टी पर लोन", "secured": True, "default_tenure": 180},
    "car_loan": {"label": "Car loan", "hi": "कार लोन", "secured": True, "default_tenure": 60},
    "two_wheeler_loan": {"label": "Two-wheeler loan", "hi": "टू-व्हीलर लोन", "secured": True, "default_tenure": 36},
    "gold_loan": {"label": "Gold loan", "hi": "गोल्ड लोन", "secured": True, "default_tenure": 12},
    "business_loan": {"label": "Business loan", "hi": "बिज़नेस लोन", "secured": False, "default_tenure": 36},
    "education_loan": {"label": "Education loan", "hi": "एजुकेशन लोन", "secured": False, "default_tenure": 120},
    "credit_card": {"label": "Credit card", "hi": "क्रेडिट कार्ड", "secured": False, "default_tenure": None},
}

LENDER_TYPES = ("Public sector bank", "Private bank", "Small finance bank", "Foreign bank", "NBFC", "Housing finance company", "Fintech NBFC")

# Used ONLY when a lender does not publish its FOIR cap; always shown to the user as Fikarta's assumption.
ASSUMED_FOIR = {"personal_loan": 50, "business_loan": 50, "education_loan": 50, "car_loan": 50, "two_wheeler_loan": 50,
                "home_loan": 55, "loan_against_property": 55, "gold_loan": None, "credit_card": None}
CARD_OBLIGATION_PCT = Decimal("0.05")  # lenders commonly count 5% of card dues as a monthly obligation (shown as an assumption)

# What the money is for decides the advice when the budget is tight. Essential needs get help finding the most
# affordable way to borrow; wants get a plan to save or wait instead of a loan that would squeeze the month.
PURPOSES: Dict[str, Dict[str, Any]] = {
    "medical": {"label": "Medical / health", "essential": True, "pat": r"medical|health|hospital|surgery|treatment|ilaaj|ilaj|dawai|bimari|operation|इलाज|अस्पताल"},
    "education": {"label": "Education", "essential": True, "pat": r"education|study|studies|college|school|fees|course|padhai|पढ़ाई"},
    "marriage": {"label": "Marriage", "essential": True, "pat": r"marriage|wedding|shaadi|shadi|vivah|शादी"},
    "home": {"label": "Home purchase / construction / repair", "essential": True, "pat": r"home|house|flat|ghar|makaan|construction|renovation|repair|घर|मकान"},
    "debt": {"label": "Pay off costlier loans or card dues", "essential": True, "pat": r"consolidat|card\s*bill|pay\s*off|close\s*(?:my\s*)?loan|balance\s*transfer|karz\s*chukana"},
    "business": {"label": "Business needs", "essential": True, "pat": r"business|shop|dukaan|stock|inventory|working\s*capital|vyapar|व्यापार"},
    "emergency": {"label": "Emergency", "essential": True, "pat": r"emergency|urgent|accident|zaroori|turant|jaldi|आपात"},
    "vehicle": {"label": "Vehicle", "essential": False, "pat": r"\bcar\b|bike|scooty|scooter|vehicle|gaadi"},
    "travel": {"label": "Travel / holiday", "essential": False, "pat": r"travel|trip|holiday|vacation|tour|ghumne|ghoomne|yatra|यात्रा"},
    "gadget": {"label": "Phone, gadget or shopping", "essential": False, "pat": r"phone|mobile|iphone|laptop|gadget|tv\b|shopping|furniture|appliance"},
    "other": {"label": "Something else", "essential": False, "pat": r"$^"},
}
URGENCY = {"now": "Today or this week", "month": "Within a month", "flexible": "I can wait 2-3 months"}

# Money that should stay free every month after all EMIs and living costs: 10% of income, at least ₹5,000.
BUFFER_PCT, BUFFER_MIN = Decimal("0.10"), 5000


def detect_purpose(text: str) -> Optional[str]:
    for k, p in PURPOSES.items():
        if re.search(p["pat"], text or "", re.I):
            return k
    return None

_PRODUCT_WORDS = [
    ("personal_loan", r"personal\s*loan|पर्सनल\s*लोन"),  # an explicit product name wins over words like "car" or "wedding"
    ("home_loan", r"home\s*loan|housing\s*loan|ghar\s*(?:ke\s*liye|lena|khareed)|flat\s*(?:ke\s*liye|lena)|house\s*(?:loan|khareed)|होम\s*लोन|घर"),
    ("loan_against_property", r"loan\s*against\s*property|\blap\b|property\s*(?:pe|par|par\s*se)\s*loan|mortgage"),
    ("car_loan", r"car\s*loan|gaadi\s*loan|\bcar\b.*\b(?:loan|lena|khareed)|कार"),
    ("two_wheeler_loan", r"two[\s-]*wheeler|bike\s*loan|scooty|scooter|motorcycle|\bbike\b"),
    ("gold_loan", r"gold\s*loan|\bsona\b|\bsone\s*(?:pe|par)|gold\s*(?:pe|par)\s*loan|गोल्ड"),
    ("business_loan", r"business\s*loan|msme|shop\s*(?:ke\s*liye|loan)|dukaan|vyapar|व्यापार|बिज़नेस"),
    ("education_loan", r"education\s*loan|study\s*loan|padhai|student\s*loan|college\s*fees|पढ़ाई"),
    ("credit_card", r"credit\s*card\s*(?:chahiye|chaiye|lena|apply|want|need|milega|get)|(?:want|need|apply\s*for|get)\s*(?:a\s*)?credit\s*card|new\s*credit\s*card"),
    ("personal_loan", r"personal\s*loan|instant\s*loan|cash\s*loan|पर्सनल\s*लोन"),
]
_WANT = re.compile(
    r"\b(?:want|need|apply|get|eligible|eligibility|qualify|can\s*i\s*get|how\s*much\s*loan|offers?|best\s*loan|which\s*(?:bank|lender)|"
    r"chahiye|chaiye|chahie|lena\s*hai|leni\s*hai|milega|milegi|mil\s*sakta|mil\s*sakti|kitna\s*loan|kaun\s*sa\s*(?:bank|loan)|"
    r"चाहिए|मिलेगा|मिल\s*सकता|लेना)\b", re.I)
_LOAN = re.compile(r"\bloan\b|\bcredit\s*card\b|लोन|क्रेडिट\s*कार्ड|karz|karza|udhaar", re.I)
_CONSTRUCTION = re.compile(r"construction|ghar\s*bana|makaan\s*bana|renovation|repair", re.I)


def detect_loan_intent(text: str) -> Optional[str]:
    """Returns the product the user wants to apply for, or None if the message is not a request for a loan or card."""
    t = text or ""
    if not (_WANT.search(t) and _LOAN.search(t)) and not re.search(r"\b(?:loan|लोन)\s*(?:chahiye|chaiye|चाहिए)", t, re.I):
        return None
    if _CONSTRUCTION.search(t):
        return "home_loan"  # home construction / renovation loans are home-loan products
    for prod, pat in _PRODUCT_WORDS:
        if re.search(pat, t, re.I):
            return prod
    return "personal_loan"


# ---------------------------------------------------------------- offers table

def load_offers(path: pathlib.Path = DATA) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    return [r for r in rows if not validate_row(r)]


def validate_row(r: Dict[str, Any]) -> List[str]:
    """Problems with one offers row (empty list = valid). Used by the loader and by the tests."""
    p: List[str] = []
    for k in ("lender", "slug", "type", "product", "source_url", "checked_on"):
        if not r.get(k):
            p.append(f"missing {k}")
    if r.get("product") not in PRODUCTS:
        p.append("unknown product")
    if r.get("type") not in LENDER_TYPES:
        p.append("unknown lender type")
    if r.get("source_url") and not str(r["source_url"]).startswith("https://"):
        p.append("source must be https")
    dom = r.get("domain")
    if dom and r.get("source_url") and dom not in str(r["source_url"]):
        p.append("source is not the lender's own site")
    for lo, hi in (("rate_min", "rate_max"), ("amount_min", "amount_max"), ("tenure_min_m", "tenure_max_m"), ("min_score", "max_score")):
        a, b = r.get(lo), r.get(hi)
        if a is not None and b is not None and a > b:
            p.append(f"{lo} > {hi}")
    for k in ("rate_min", "rate_max"):
        if r.get(k) is not None and not (0 < r[k] < 60):
            p.append(f"{k} out of range")
    for k in ("min_score", "max_score"):
        if r.get(k) is not None and not (300 <= r[k] <= 900):
            p.append(f"{k} out of range")
    if r.get("max_foir") is not None and not (10 <= r["max_foir"] <= 90):
        p.append("max_foir out of range")
    if r.get("checked_on") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r["checked_on"])):
        p.append("checked_on must be YYYY-MM-DD")
    return p


# ---------------------------------------------------------------- the user's numbers

def _d(v) -> Optional[Decimal]:
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v).replace(",", ""))
    except Exception:
        return None


def obligations(rep: Optional[dict], told: Dict[str, Any], statement: Optional[dict] = None) -> Dict[str, Any]:
    """Monthly obligations from the report (exact), regular payments (same amount 3 months running), the user's own
    figure for EMIs the report does not show, and card dues (5% assumption, labelled)."""
    accts = (rep or {}).get("accounts") or []
    live = [a for a in accts if a.get("status") not in ("Closed",)]
    lines: List[Dict[str, Any]] = []
    unknown: List[str] = []
    for a in live:
        name = f"{a.get('lender')} {a.get('type')}"
        if a.get("type") == "Credit Card":
            bal = _d(a.get("balance")) or Decimal(0)
            if bal > 0:
                lines.append({"item": name, "monthly": int((bal * CARD_OBLIGATION_PCT).to_integral_value()), "basis": "assumed 5% of card balance"})
            continue
        emi = _d(a.get("emi"))
        if emi is not None and emi > 0:
            lines.append({"item": name, "monthly": int(emi), "basis": "EMI on your report"})
            continue
        paid = [_d(h.get("paid")) for h in (a.get("payment_history") or [])[:3]]
        bal = _d(a.get("balance"))
        if len(paid) == 3 and all(x is not None and x >= 100 for x in paid) and len(set(paid)) == 1 and (bal is None or bal > 0):
            lines.append({"item": name, "monthly": int(paid[0]), "basis": "same amount paid in each of the last 3 months (report)"})
        elif bal is None or bal > 0:
            unknown.append(name)
    if statement and statement.get("emi_debits"):
        # EMIs seen in the bank statement that are not already counted from the report
        seen = {l["monthly"] for l in lines}
        for e in statement["emi_debits"]:
            if e["monthly"] not in seen:
                lines.append({"item": e["label"], "monthly": int(e["monthly"]), "basis": "EMI debit in your bank statement"})
    extra = told.get("missing_emis")
    if extra not in (None, ""):
        lines.append({"item": "EMIs not shown on your report (you told Fikarta)", "monthly": int(Decimal(str(extra))), "basis": "you told Fikarta"})
        unknown = []
    return {"lines": lines, "total": sum(l["monthly"] for l in lines), "unknown": unknown}


def income(told: Dict[str, Any], statement: Optional[dict] = None) -> Tuple[Optional[int], str]:
    if statement and statement.get("monthly_salary"):
        return int(statement["monthly_salary"]), "salary credits in your bank statement"
    v = told.get("monthly_income")
    if v not in (None, ""):
        return int(Decimal(str(v))), "you told Fikarta"
    return None, ""


def emi(principal: float, rate_pa: float, months: int) -> int:
    m = rate_pa / 12 / 100
    if months <= 0:
        return 0
    if m == 0:
        return round(principal / months)
    f = (1 + m) ** months
    return round(principal * m * f / (f - 1))


def principal_for(emi_amt: float, rate_pa: float, months: int) -> int:
    m = rate_pa / 12 / 100
    if emi_amt <= 0 or months <= 0:
        return 0
    if m == 0:
        return int(emi_amt * months)
    return int(emi_amt * (1 - (1 + m) ** -months) / m)


def report_flags(rep: Optional[dict]) -> Dict[str, Any]:
    accts = (rep or {}).get("accounts") or []
    live = [a for a in accts if a.get("status") not in ("Closed",)]
    return {
        "late_open": sum(1 for a in live if (a.get("dpd_events") or 0) > 0),
        "overdue": int(sum((_d(a.get("overdue")) or 0) for a in live)),
        "written_off": sum(1 for a in accts if a.get("status") in ("Written-Off", "Suit Filed") or (_d(a.get("written_off_amount")) or 0) > 0),
        "settled": sum(1 for a in accts if a.get("status") == "Settled" or (_d(a.get("settlement_amount")) or 0) > 0),
        "enquiries_6m": (rep or {}).get("enquiries_6m"),
    }


# ---------------------------------------------------------------- what to ask

def expenses(told: Dict[str, Any], statement: Optional[dict] = None, emi_total: int = 0) -> Tuple[Optional[int], str]:
    """Monthly living costs. From the bank statement: average monthly spending minus EMIs (exact); else what the user told."""
    if statement and statement.get("monthly_lifestyle") is not None:
        return int(statement["monthly_lifestyle"]), f"living costs in your bank statement ({statement.get('lifestyle_months')} full months)"
    if statement and statement.get("outflow_by_month"):
        months = list(statement["outflow_by_month"].values())
        if months:
            avg = sum(months) / len(months)
            return max(int(avg - (statement.get("emi_total") or 0)), 0), f"average spending in your bank statement ({len(months)} months)"
    v = told.get("monthly_expenses")
    if v not in (None, ""):
        return int(Decimal(str(v))), "you told Fikarta"
    return None, ""


def budget(rep: Optional[dict], told: Dict[str, Any], statement: Optional[dict] = None) -> Dict[str, Any]:
    """Income − current EMIs − living costs = money left; the new EMI must fit in it with a safety buffer kept free."""
    inc, inc_src = income(told, statement)
    ob = obligations(rep, told, statement)
    exp, exp_src = expenses(told, statement, ob["total"])
    if inc is None:
        return {"income": None}
    left = inc - ob["total"] - (exp or 0)
    buffer = max(int(Decimal(inc) * BUFFER_PCT), BUFFER_MIN)
    return {"income": inc, "income_source": inc_src, "current_emis": ob["total"], "expenses": exp, "expenses_source": exp_src,
            "left_before_loan": left, "buffer": buffer, "max_new_emi": max(left - buffer, 0)}


def missing_inputs(product: str, rep: Optional[dict], told: Dict[str, Any], statement: Optional[dict] = None) -> List[str]:
    """Fields still needed before offers can be computed, in the order they should be asked."""
    need: List[str] = []
    if rep is None or rep.get("score") is None:
        need.append("report")
    if told.get("loan_purpose") in (None, ""):
        need.append("loan_purpose")
    if told.get("loan_urgency") in (None, ""):
        need.append("loan_urgency")
    if product == "gold_loan":
        return need  # gold loans are priced on the gold, not on income
    if told.get("employment_type") in (None, ""):
        need.append("employment_type")
    if income(told, statement)[0] is None:
        need.append("monthly_income")
    if expenses(told, statement)[0] is None:
        need.append("monthly_expenses")
    if obligations(rep, told, statement)["unknown"] and told.get("missing_emis") in (None, ""):
        need.append("missing_emis")
    return need


# ---------------------------------------------------------------- matching

def match(product: str, rep: dict, told: Dict[str, Any], statement: Optional[dict] = None, offers: Optional[List[dict]] = None,
          amount: Optional[int] = None, tenure: Optional[int] = None) -> Dict[str, Any]:
    offers = load_offers() if offers is None else offers
    score = rep.get("score")
    inc, inc_src = income(told, statement)
    ob = obligations(rep, told, statement)
    flags = report_flags(rep)
    bud = budget(rep, told, statement)
    emp = (told.get("employment_type") or "").lower()
    amount = amount or (int(Decimal(str(told["loan_amount_needed"]))) if told.get("loan_amount_needed") not in (None, "") else None)
    out: List[Dict[str, Any]] = []
    for o in offers:
        if o["product"] != product:
            continue
        reasons: List[str] = []
        blocked = False
        if o.get("min_score") is not None and score is not None and score < o["min_score"]:
            blocked = True
            reasons.append(f"needs a score of {o['min_score']}+ (yours is {score})")
        if o.get("employment") and emp and not any(emp.startswith(e) for e in o["employment"]):
            blocked = True
            reasons.append("not offered for your type of work")
        if o.get("min_income") and inc is not None and inc < o["min_income"]:
            blocked = True
            reasons.append(f"needs income of ₹{o['min_income']:,}+ a month")
        foir_cap = o.get("max_foir") if o.get("max_foir") is not None else ASSUMED_FOIR.get(product)
        foir_published = o.get("max_foir") is not None
        rate_lo, rate_hi = o.get("rate_min"), o.get("rate_max")
        months = tenure or o.get("tenure_max_m") or PRODUCTS[product]["default_tenure"] or 12
        if o.get("tenure_max_m"):
            months = min(months, o["tenure_max_m"])
        if o.get("tenure_min_m"):
            months = max(months, o["tenure_min_m"])
        max_amt = None
        if foir_cap is not None and inc and rate_lo:
            room = inc * foir_cap / 100 - ob["total"]  # what the lender allows
            if bud.get("expenses") is not None:
                room = min(room, bud["max_new_emi"])  # what the user's month can actually carry
            max_amt = principal_for(room, rate_lo, months) if room > 0 else 0
            if o.get("amount_max"):
                max_amt = min(max_amt, o["amount_max"])
            if o.get("amount_min") and max_amt < o["amount_min"]:
                blocked = True
                reasons.append("your EMIs already use most of your income for this lender")
        want = amount if amount else max_amt
        if want and o.get("amount_max") and want > o["amount_max"]:
            want = o["amount_max"]
        emi_lo = emi(want, rate_lo, months) if (want and rate_lo) else None
        emi_hi = emi(want, rate_hi, months) if (want and rate_hi) else None
        foir_after = round((ob["total"] + (emi_lo or 0)) / inc * 100) if (inc and emi_lo) else None
        left_after = (bud["left_before_loan"] - emi_lo) if (bud.get("expenses") is not None and emi_lo is not None) else None
        # approval chance: a guide from published criteria and the report
        if blocked:
            chance = "Not eligible"
        else:
            pts = 0
            ref = o.get("min_score") or 700
            if score is not None:
                pts += 2 if score >= ref + 50 else (1 if score >= ref else -1)
            if foir_after is not None and foir_cap:
                if amount:
                    pts += 1 if foir_after <= foir_cap - 10 else (0 if foir_after <= foir_cap else -2)
                elif max_amt:
                    pts += 1  # no amount asked: the card is sized to fit the budget, so it sits at the limit by design
            if flags["late_open"] or flags["overdue"]:
                pts -= 2
            if flags["written_off"] or flags["settled"]:
                pts -= 2
            if (flags["enquiries_6m"] or 0) > 3:
                pts -= 1
            chance = "High" if pts >= 3 else ("Medium" if pts >= 1 else "Low")
            if amount and max_amt is not None and amount > max_amt:
                chance = "Low"
                reasons.append(f"₹{amount:,} is above what your budget supports here (about ₹{max_amt:,})")
            if left_after is not None and left_after < bud["buffer"]:
                reasons.append(f"after this EMI only ₹{max(left_after, 0):,} would be left each month")
        out.append({
            "lender": o["lender"], "slug": o["slug"], "type": o["type"], "logo": f"/api/v1/logos/{o['slug']}.png",
            "rate_min": rate_lo, "rate_max": rate_hi, "amount_min": o.get("amount_min"), "amount_max": o.get("amount_max"),
            "tenure_months": months, "fee": o.get("fee"), "min_score": o.get("min_score"),
            "max_foir": foir_cap, "foir_published": foir_published,
            "up_to": max_amt, "amount": want, "emi_from": emi_lo, "emi_to": emi_hi, "foir_after": foir_after, "left_after": left_after,
            "chance": chance, "reasons": reasons, "source_url": o["source_url"], "checked_on": o["checked_on"],
        })
    rank = {"High": 0, "Medium": 1, "Low": 2, "Not eligible": 3}
    out.sort(key=lambda x: (rank[x["chance"]], x["rate_min"] if x["rate_min"] is not None else 99, -(x["up_to"] or 0)))
    return {
        "product": product, "label": PRODUCTS[product]["label"],
        "basis": {"score": score, "bureau": rep.get("bureau"), "report_date": rep.get("report_date"),
                  "monthly_income": inc, "income_source": inc_src, "obligations": ob, "flags": flags,
                  "employment_type": emp or None, "amount": amount, "budget": bud,
                  "purpose": told.get("loan_purpose"), "urgency": told.get("loan_urgency")},
        "offers": out,
        "advice": advice(told.get("loan_purpose"), told.get("loan_urgency"), bud, out, flags, rep),
    }


def advice(purpose: Optional[str], urgency: Optional[str], bud: Dict[str, Any], offers: List[dict], flags: Dict[str, Any],
           rep: Optional[dict]) -> Dict[str, Any]:
    """What Fikarta recommends, from the budget, the purpose and the timing. Deterministic and explained."""
    key = purpose if purpose in PURPOSES else (detect_purpose(purpose or "") or "other")
    p = PURPOSES[key]
    essential = p["essential"]
    tight = bud.get("expenses") is not None and bud["max_new_emi"] <= 0
    thin = bud.get("expenses") is not None and 0 < bud["max_new_emi"] < max(bud["buffer"], 3000)
    steps: List[str] = []
    # report fixes that usually get a better rate if the user can wait
    util = (rep or {}).get("utilisation")
    fixable = []
    if util is not None and util > 30:
        fixable.append(f"bring card usage from {util}% to under 30%")
    if flags.get("overdue"):
        fixable.append(f"clear the overdue amount of ₹{flags['overdue']:,}")
    if (flags.get("enquiries_6m") or 0) > 3:
        fixable.append("avoid new loan or card applications for a while")
    if tight or thin:
        if essential:
            verdict = "borrow_carefully"
            steps += ["Borrow only what is needed: a smaller amount or a longer tenure keeps the EMI inside your budget.",
                      "A gold loan or a loan against a fixed deposit usually costs less than a personal loan."]
        else:
            verdict = "wait_and_save"
            save = max(bud.get("left_before_loan") or 0, 0)
            steps += ["Your month has little room for another EMI. For this purpose, saving first is safer than a loan."
                      + (f" Putting aside about ₹{save:,} a month builds the amount without interest." if save > 0 else "")]
    else:
        verdict = "go_ahead" if offers and any(o["chance"] in ("High", "Medium") for o in offers) else "improve_first"
    if urgency == "flexible" and fixable:
        steps.append("You can wait, so first " + "; ".join(fixable) + ". That usually means a lower rate.")
    elif urgency == "now" and verdict in ("go_ahead", "borrow_carefully"):
        steps.append("You need it soon: apply to the top match first, one application at a time, so enquiries don't pile up.")
    elif urgency == "month" and fixable:
        steps.append("In the next few weeks: " + "; ".join(fixable) + ", then apply.")
    return {"verdict": verdict, "essential": essential, "purpose_label": p["label"], "steps": steps}


# ---------------------------------------------------------------- reply text (deterministic, in the user's language)

def inr(n: Optional[float]) -> str:
    if n is None:
        return "NA"
    s = str(int(round(n)))
    if len(s) <= 3:
        return "₹" + s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return "₹" + ",".join(parts + [tail])


ASK_TEXT = {
    "loan_purpose": {"english": "What is the loan for?", "hinglish": "Loan kis kaam ke liye chahiye?", "hindi": "लोन किस काम के लिए चाहिए?",
                     "options": [k for k in PURPOSES]},
    "loan_urgency": {"english": "When do you need the money?", "hinglish": "Paise kab tak chahiye?", "hindi": "पैसे कब तक चाहिए?",
                     "options": list(URGENCY)},
    "employment_type": {"english": "What do you do for work?", "hinglish": "Aap kya kaam karte hain?", "hindi": "आप क्या काम करते हैं?",
                        "options": ["salaried", "self-employed", "business owner", "freelancer"]},
    "monthly_income": {"english": "What is your monthly take-home income?", "hinglish": "Aapki mahine ki in-hand income kitni hai?",
                       "hindi": "आपकी महीने की इन-हैंड आय कितनी है?", "options": []},
    "monthly_expenses": {"english": "Roughly how much do you spend each month on living costs (rent, food, bills, travel), not counting EMIs? "
                                    "Or upload a bank statement and I'll work it out exactly.",
                         "hinglish": "EMI chhod kar har mahine ghar ke kharche (kiraya, khana, bills, travel) kitne hote hain? "
                                     "Ya bank statement upload karein, main exact nikal dunga.",
                         "hindi": "EMI छोड़कर हर महीने घर के खर्च (किराया, खाना, बिल, यात्रा) कितने होते हैं? या बैंक स्टेटमेंट अपलोड करें, मैं सटीक निकाल दूँगा।",
                         "options": []},
    "missing_emis": {"english": "Your report doesn't show the EMI for {loans}. What do you pay for these each month in total?",
                     "hinglish": "Aapki report mein {loans} ki EMI nahi dikh rahi. Inke liye har mahine total kitna bharte hain?",
                     "hindi": "आपकी रिपोर्ट में {loans} की EMI नहीं दिख रही। इनके लिए हर महीने कुल कितना भरते हैं?", "options": []},
    "report": {"english": "I need your credit report first to check which lenders fit you.",
               "hinglish": "Kaun se lender aapke liye sahi hain, yeh dekhne ke liye pehle aapki credit report chahiye.",
               "hindi": "कौन से लेंडर आपके लिए सही हैं, यह देखने के लिए पहले आपकी क्रेडिट रिपोर्ट चाहिए।", "options": []},
}
OPTION_LABELS = {**{k: v["label"] for k, v in PURPOSES.items()}, **URGENCY,
                 "salaried": "Salaried", "self-employed": "Self-employed", "business owner": "Business owner", "freelancer": "Freelancer"}


def ask_action(field: str, lang: str, rep: Optional[dict], told: Dict[str, Any], product: str) -> Tuple[str, Dict[str, Any]]:
    t = ASK_TEXT[field]
    loans = ", ".join(obligations(rep, told)["unknown"][:3])
    q = t.get(lang, t["english"]).format(loans=loans)
    if field == "report":
        return q, {"type": "fetch_report", "needs": ["upload"]}
    act = {"type": "ask", "field": field, "question": q, "product": product,
           "options": [{"value": o, "label": OPTION_LABELS.get(o, o)} for o in t["options"]],
           "input": "money" if field in ("monthly_income", "missing_emis", "monthly_expenses") else "choice"}
    if field == "monthly_expenses":
        act["alt"] = {"type": "upload_statement", "label": "Upload bank statement"}
    return q, act


_T = {
    "english": {"basis": "From your {src}", "score": "Credit score", "income": "Monthly income", "emis": "Current EMIs",
                "exp": "Living costs", "left": "Left each month before a new loan", "newemi": "New EMI that fits your budget",
                "none": "None of the lenders in Fikarta's list match you for a {label} right now. The reasons are on each card.",
                "fit": "{n} lender(s) fit you for a {label}. Best match: {lender}, from {rate}% a year{upto}.",
                "upto": ", up to {amt}", "final": "Rates and amounts are each lender's published terms; the lender makes the final decision.",
                "wait": "My advice: wait and save rather than borrow for this.", "careful": "My advice: borrow only what you need, at the lowest EMI.",
                "improve": "My advice: improve your report first; it will get you better offers."},
    "hinglish": {"basis": "Aapki {src} ke hisaab se", "score": "Credit score", "income": "Mahine ki income", "emis": "Abhi ki EMIs",
                 "exp": "Ghar ke kharche", "left": "Naye loan se pehle har mahine bachta hai", "newemi": "Budget mein fit hone wali nayi EMI",
                 "none": "Abhi Fikarta ki list mein koi lender {label} ke liye match nahi karta. Har card par reason diya hai.",
                 "fit": "{n} lender aapke liye sahi hain. Best match: {lender}, {rate}% saalana se{upto}.",
                 "upto": ", {amt} tak", "final": "Rate aur amount lender ki published terms hain; final faisla lender ka hota hai.",
                 "wait": "Meri salah: is kaam ke liye loan ki jagah thoda ruk kar bachat karein.",
                 "careful": "Meri salah: utna hi loan lein jitna zaroori hai, sabse kam EMI par.",
                 "improve": "Meri salah: pehle report sudharein, phir behtar offer milenge."},
    "hindi": {"basis": "आपकी {src} के आधार पर", "score": "क्रेडिट स्कोर", "income": "मासिक आय", "emis": "अभी की EMI",
              "exp": "घर के खर्च", "left": "नए लोन से पहले हर महीने बचता है", "newemi": "बजट में फिट होने वाली नई EMI",
              "none": "अभी Fikarta की सूची में कोई लेंडर {label} के लिए मेल नहीं खाता। हर कार्ड पर कारण दिए हैं।",
              "fit": "{n} लेंडर आपके लिए सही हैं। सबसे अच्छा: {lender}, {rate}% सालाना से{upto}।",
              "upto": ", {amt} तक", "final": "दरें और राशि लेंडर की प्रकाशित शर्तें हैं; अंतिम फैसला लेंडर का होता है।",
              "wait": "मेरी सलाह: इस काम के लिए लोन की जगह थोड़ा रुककर बचत करें।",
              "careful": "मेरी सलाह: उतना ही लोन लें जितना ज़रूरी है, सबसे कम EMI पर।",
              "improve": "मेरी सलाह: पहले रिपोर्ट सुधारें, फिर बेहतर ऑफ़र मिलेंगे।"},
}


def reply_text(res: Dict[str, Any], lang: str) -> str:
    t = _T.get(lang, _T["english"])
    b = res["basis"]
    bud = b.get("budget") or {}
    ok = [o for o in res["offers"] if o["chance"] != "Not eligible"]
    label = res["label"].lower()
    src = f"{b['bureau'] or 'bureau'} report" + (f" ({b['report_date']})" if b.get("report_date") else "")
    rows = [(t["score"], str(b["score"]))]
    if bud.get("income") is not None:
        rows.append((t["income"], inr(bud["income"])))
    rows.append((t["emis"], inr(b["obligations"]["total"])))
    if bud.get("expenses") is not None:
        rows += [(t["exp"], inr(bud["expenses"])), (t["left"], inr(bud["left_before_loan"])), (t["newemi"], inr(bud["max_new_emi"]))]
    head = {"english": ("Your numbers", "Amount"), "hinglish": ("Aapke numbers", "Amount"), "hindi": ("आपके आँकड़े", "राशि")}.get(lang, ("Your numbers", "Amount"))
    table = f"| {head[0]} | {head[1]} |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in rows)
    parts = [t["basis"].format(src=src) + ":", table]
    if not ok:
        parts.append(t["none"].format(label=label))
    else:
        best = ok[0]
        parts.append(t["fit"].format(n=len(ok), label=label, lender=best["lender"], rate=best["rate_min"],
                                     upto=t["upto"].format(amt=inr(best["up_to"])) if best.get("up_to") else ""))
    v = (res.get("advice") or {}).get("verdict")
    if v == "wait_and_save":
        parts.append(t["wait"])
    elif v == "borrow_carefully":
        parts.append(t["careful"])
    elif v == "improve_first":
        parts.append(t["improve"])
    parts.append(t["final"])
    return "\n\n".join(parts)
