"""Questions about the user's own money, answered exactly from their uploaded bank statement.

"How much did I spend on liquor?", "kharcha kitna hua", "money flow last month", "how much did I invest?" are caught
before the AI model. Without a statement, Fikarta AI asks for one. With one, every transaction has a category (rules
below, applied to the bank's narration) and the answer is computed here: totals, by month, with the top merchants.
The model never computes these numbers.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

# category -> narration keywords (lower case). Order matters: first match wins.
CATEGORIES: List[Tuple[str, str, str]] = [
    ("salary", "Salary", r"\bsal(ary)?\b|payroll|salary cr"),
    ("emi", "EMIs and loan repayments", r"\bnach\b|\bach\b|\becs\b|\bemi\b|loan|finance ltd|bajaj fin|hdb fin|tata cap|home credit"),
    ("investment", "Investments", r"\bsip\b|mutual ?fund|\bmf\b|zerodha|groww|upstox|kuvera|\bnps\b|\bppf\b|\brd\b|recurring dep|\bfd\b|fixed dep|angel ?one|paytm money|coin by"),
    ("insurance", "Insurance", r"insurance|\blic\b|premium|policy ?bazaar|acko|hdfc life|icici pru|star health|max life|digit insur"),
    ("liquor", "Liquor and bars", r"liquor|\bwines?\b|wine shop|beer|\bbar\b|brewer|spirits|\btheka\b|pub\b|tavern|whisky|daru|tonique|living liquidz|madhuloka|\bbrew"),
    ("food", "Food delivery and restaurants", r"swiggy|zomato|eatsure|dominos|domino|pizza|mcdonald|kfc|burger|restaurant|cafe|\bdhaba\b|starbucks|haldiram|food"),
    ("grocery", "Groceries", r"bigbasket|big basket|blinkit|zepto|instamart|dmart|d-mart|grocer|kirana|jiomart|reliance fresh|more retail|supermarket|spencer"),
    ("fuel", "Fuel", r"petrol|diesel|\bfuel\b|hpcl|bpcl|iocl|indian oil|bharat petro|hp pay|shell\b|\bcng\b"),
    ("shopping", "Shopping", r"amazon|flipkart|myntra|ajio|nykaa|meesho|tata cliq|croma|reliance digital|decathlon|ikea|lifestyle|westside|pantaloon"),
    ("rent", "Rent", r"\brent\b|landlord|nobroker|house rent|pg rent"),
    ("bills", "Bills and recharges", r"electric|bescom|mseb|tneb|bses|tata power|adani elec|water bill|\bgas\b|indane|\bhp gas\b|broadband|jio|airtel|\bvi\b|vodafone|bsnl|recharge|dth|tatasky|tata play|postpaid|bill ?pay"),
    ("travel", "Travel and transport", r"irctc|uber|\bola\b|rapido|makemytrip|goibibo|indigo|air india|vistara|akasa|redbus|metro|fastag|cleartrip|yatra|ixigo"),
    ("medical", "Medical", r"pharma|apollo|medplus|1mg|netmeds|hospital|clinic|diagnost|\blab\b|chemist|medical|practo|pharmeasy"),
    ("entertainment", "Entertainment and subscriptions", r"netflix|prime video|hotstar|spotify|youtube|bookmyshow|pvr|inox|sonyliv|zee5|apple\.com|google play"),
    ("education", "Education", r"school|college|universit|tuition|byju|unacademy|coursera|udemy|fees"),
    ("cash", "Cash withdrawals", r"\batm\b|cash wdl|cash withdrawal|\bcwdr\b|nwd\b"),
    ("card", "Credit card payments", r"credit card|card pay|cc pay|\bcred\b|billdesk.*card"),
    ("interest", "Interest received", r"\bint(erest)?\.? ?(pd|paid|cr|credit)|interest"),
    ("transfer", "Transfers to people (UPI / NEFT / IMPS)", r"\bupi\b|\bimps\b|\bneft\b|\brtgs\b|transfer|\btrf\b|\bto\b"),
]
LABEL = {k: lbl for k, lbl, _ in CATEGORIES}
LABEL["other"] = "Other"
_RX = [(k, re.compile(p, re.I)) for k, _, p in CATEGORIES]


def categorise(narration: str, kind: str) -> str:
    n = narration or ""
    for k, rx in _RX:
        if k == "salary" and kind != "credit":
            continue
        if k == "interest" and kind != "credit":
            continue
        if rx.search(n):
            return k
    return "other"


def mask(narration: str) -> str:
    """No account numbers, card numbers, UPI handles or phone numbers are kept in stored narrations."""
    n = re.sub(r"(?<![\w.])[a-z0-9.]+@[a-z]+(?![a-z])", "[upi]", narration or "", flags=re.I)  # UPI handle only
    n = re.sub(r"\b\d{6,}\b", lambda m: "XX" + m.group(0)[-4:], n)
    return re.sub(r"\s+", " ", n).strip()[:80]


# ---------------------------------------------------------------- understanding the question
_MONEY_Q = re.compile(
    r"\b(spen[dt]|spending|expense|expenditure|kharch[ae]?|kharcha|money flow|cash ?flow|paisa kaha|paise kahan|where (did|does) my money|"
    r"how much (did|have) i (pay|paid|spend|spent|invest|invested|receive|received|get|got)|kitna (kharch|diya|gaya|invest|bheja|aaya)|"
    r"budget|income (vs|versus|and) (expense|spend)|savings? rate|statement|transactions?|debited|credited|liquor|alcohol|daru|sharab|"
    r"invest(ed|ment)s?|swiggy|zomato|amazon|petrol|fuel|rent|groceries|grocery|atm|cash withdrawal|salary credit)\b", re.I)
_LOAN_ONLY = re.compile(r"\b(loan chahiye|want a loan|need a loan|apply)\b", re.I)
_SYN = {"alcohol": "liquor", "daru": "liquor", "sharab": "liquor", "wine": "liquor", "beer": "liquor", "bar": "liquor",
        "restaurant": "food", "khana": "food", "groceries": "grocery", "kirana": "grocery", "petrol": "fuel", "diesel": "fuel",
        "invest": "investment", "investments": "investment", "sip": "investment", "mutual fund": "investment", "emi": "emi", "loan": "emi",
        "recharge": "bills", "electricity": "bills", "bill": "bills", "atm": "cash", "cash": "cash", "medicine": "medical", "doctor": "medical",
        "travel": "travel", "uber": "travel", "ola": "travel", "flight": "travel", "train": "travel", "shopping": "shopping",
        "insurance": "insurance", "rent": "rent", "salary": "salary", "netflix": "entertainment", "movie": "entertainment",
        "transfer": "transfer", "fees": "education", "school": "education", "credit card": "card"}


_ASKING = re.compile(r"\?|\b(how much|how many|kitna|kitne|kitni|total|kaha|kahan|where|show|breakdown|summary|list|tell me|batao|bataiye|"
                     r"money flow|cash ?flow|spent|spend|spending|kharch|expense)\b", re.I)


def is_money_question(text: str) -> bool:
    """A question about the user's own money (asking word + money topic). 'I earn 50000 and pay 18000 rent' is the user
    telling us about themselves (saved to their profile by the AI path), not a question."""
    t = text or ""
    return bool(_MONEY_Q.search(t)) and bool(_ASKING.search(t)) and not _LOAN_ONLY.search(t)


def asked_category(text: str) -> Optional[str]:
    t = (text or "").lower()
    for k, _, p in CATEGORIES:
        if re.search(p, t, re.I) and k not in ("transfer",):
            return k
    for w, k in _SYN.items():
        if re.search(rf"\b{re.escape(w)}\b", t):
            return k
    return None


def asked_merchant(text: str) -> Optional[str]:
    m = re.search(r"\b(?:on|at|to|for|from)\s+([a-z][a-z0-9 &.'-]{2,30}?)(?:\s+(?:in|last|this|during|per|kitna|kitne|so far|till)\b|[?.!]|$)", (text or "").lower())
    return m.group(1).strip() if m else None


def asked_month(text: str, months: List[str]) -> Optional[str]:
    t = (text or "").lower()
    names = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    for i, n in enumerate(names):
        if re.search(rf"\b{n}[a-z]*\b", t):
            hits = [m for m in months if m.endswith(f"-{i + 1:02d}")]
            if hits:
                return hits[-1]
    if re.search(r"last month|pichle mahine|previous month", t) and len(months) >= 2:
        return months[-2] if len(months) >= 2 else months[-1]
    if re.search(r"this month|is mahine", t) and months:
        return months[-1]
    return None


# ---------------------------------------------------------------- answering
def inr(n) -> str:
    s = str(int(round(n)))
    if len(s) <= 3:
        return "₹" + s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join(([head] if head else []) + parts + [tail])


def month_name(m: str) -> str:
    import datetime as dt
    y, mo = map(int, m.split("-"))
    return dt.date(y, mo, 1).strftime("%b %Y")


ASK_UPLOAD = {"english": "To answer questions about your spending and money flow, I need your bank statement. Upload the PDF statement from "
                         "your net banking (last 3 to 6 months) and I'll work it out exactly from your transactions.",
              "hinglish": "Aapke kharche aur money flow ke sawal ke liye mujhe aapka bank statement chahiye. Net banking se PDF statement "
                          "(pichle 3 se 6 mahine) upload karein, main aapke transactions se exact hisaab nikal dunga.",
              "hindi": "आपके खर्च और पैसों के हिसाब के सवाल के लिए मुझे आपका बैंक स्टेटमेंट चाहिए। नेट बैंकिंग से PDF स्टेटमेंट (पिछले 3 से 6 महीने) "
                       "अपलोड करें, मैं आपके लेन-देन से सटीक हिसाब निकाल दूँगा।"}


def answer(question: str, st: Dict[str, Any], lang: str = "english") -> str:
    tx = st.get("tx") or []
    if not tx:
        return ("Your saved statement summary is from before Fikarta kept transactions. Please upload the statement again so I can "
                "answer from each transaction.")
    months = sorted({t["date"][:7] for t in tx})
    mo = asked_month(question, months)
    rows = [t for t in tx if not mo or t["date"].startswith(mo)]
    period = month_name(mo) if mo else f"{month_name(months[0])} to {month_name(months[-1])}"
    src = f"from your {st.get('bank') or 'bank'} statement ({st.get('from')} to {st.get('to')})"
    cat = asked_category(question)
    merch = None if cat else asked_merchant(question)
    if cat or merch:
        if cat:
            hits = [t for t in rows if t.get("category") == cat]
            what = LABEL[cat].lower()
        else:
            hits = [t for t in rows if merch in t["narration"].lower()]
            what = f"'{merch}'"
        credit = cat in ("salary", "interest")
        hits = [t for t in hits if (t["type"] == "credit") == credit]
        total = sum(t["amount"] for t in hits)
        if not hits:
            return f"I found no {what} transactions in {period} {src}." + (
                " If a payment went by UPI to a person, it shows as a transfer, not by shop type." if cat == "liquor" else "")
        by_m = defaultdict(float)
        for t in hits:
            by_m[t["date"][:7]] += t["amount"]
        lines = [f"You {'received' if credit else 'spent'} **{inr(total)}** on {what} in {period} ({len(hits)} transactions), {src}.", "",
                 "| Month | Amount | Transactions |", "|---|---|---|"]
        for m in sorted(by_m):
            lines.append(f"| {month_name(m)} | {inr(by_m[m])} | {sum(1 for t in hits if t['date'].startswith(m))} |")
        top = sorted(hits, key=lambda t: -t["amount"])[:3]
        lines += ["", "Largest: " + "; ".join(f"{inr(t['amount'])} on {t['date']} ({t['narration']})" for t in top)]
        return "\n".join(lines)
    # overall money flow: in, out, by category
    inflow = sum(t["amount"] for t in rows if t["type"] == "credit")
    outflow = sum(t["amount"] for t in rows if t["type"] == "debit")
    by_c = defaultdict(float)
    for t in rows:
        if t["type"] == "debit":
            by_c[t.get("category") or "other"] += t["amount"]
    lines = [f"Your money flow in {period}, {src}:", "", f"- Money in: **{inr(inflow)}**", f"- Money out: **{inr(outflow)}**",
             f"- Net: **{inr(inflow - outflow)}**" if inflow >= outflow else f"- Net: **-{inr(outflow - inflow)}** (more went out than came in)", "",
             "| Where it went | Amount | Share |", "|---|---|---|"]
    for k, v in sorted(by_c.items(), key=lambda x: -x[1]):
        lines.append(f"| {LABEL.get(k, k)} | {inr(v)} | {v / outflow * 100:.0f}% |" if outflow else f"| {LABEL.get(k, k)} | {inr(v)} | - |")
    return "\n".join(lines)
