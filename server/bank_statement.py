"""Bank statement PDF reader (any Indian bank's text PDF).

Accuracy rule: a transaction is accepted only when its running balance reconciles with the previous balance
(previous ± amount = balance, to the paisa). The direction (credit or debit) comes from that arithmetic, never from a
guess. If fewer than 90% of the rows reconcile, the statement is refused with a clear message instead of giving wrong
numbers. Scanned (image) PDFs have no text and are refused.

Output is a summary used for eligibility: salary credits, EMI / NACH debits, bounces, monthly inflow and outflow,
average balance. Account numbers and names are never kept; only the bank name and the last 4 digits of the account.
"""
from __future__ import annotations

import io
import re
import statistics
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

BANKS = [
    ("HDFC Bank", r"HDFC\s*BANK"), ("ICICI Bank", r"ICICI\s*BANK"), ("State Bank of India", r"STATE\s*BANK\s*OF\s*INDIA|\bSBI\b"),
    ("Axis Bank", r"AXIS\s*BANK"), ("Kotak Mahindra Bank", r"KOTAK"), ("IDFC FIRST Bank", r"IDFC\s*FIRST"),
    ("IndusInd Bank", r"INDUSIND"), ("Yes Bank", r"YES\s*BANK"), ("Punjab National Bank", r"PUNJAB\s*NATIONAL|\bPNB\b"),
    ("Bank of Baroda", r"BANK\s*OF\s*BARODA"), ("Canara Bank", r"CANARA\s*BANK"), ("Union Bank of India", r"UNION\s*BANK"),
    ("Bank of India", r"BANK\s*OF\s*INDIA"), ("Indian Bank", r"INDIAN\s*BANK"), ("Federal Bank", r"FEDERAL\s*BANK"),
    ("AU Small Finance Bank", r"AU\s*SMALL\s*FINANCE"), ("RBL Bank", r"\bRBL\s*BANK"), ("IDBI Bank", r"\bIDBI\b"),
    ("Central Bank of India", r"CENTRAL\s*BANK\s*OF\s*INDIA"), ("Indian Overseas Bank", r"INDIAN\s*OVERSEAS"),
    ("UCO Bank", r"\bUCO\s*BANK"), ("Bank of Maharashtra", r"BANK\s*OF\s*MAHARASHTRA"), ("Punjab & Sind Bank", r"PUNJAB\s*&?\s*SIND"),
    ("Bandhan Bank", r"BANDHAN"), ("South Indian Bank", r"SOUTH\s*INDIAN\s*BANK"), ("Karnataka Bank", r"KARNATAKA\s*BANK"),
    ("City Union Bank", r"CITY\s*UNION"), ("Karur Vysya Bank", r"KARUR\s*VYSYA"), ("DCB Bank", r"\bDCB\s*BANK"),
    ("Equitas Small Finance Bank", r"EQUITAS"), ("Ujjivan Small Finance Bank", r"UJJIVAN"), ("Jana Small Finance Bank", r"JANA\s*SMALL"),
    ("Paytm Payments Bank", r"PAYTM\s*PAYMENTS"), ("Airtel Payments Bank", r"AIRTEL\s*PAYMENTS"), ("Fino Payments Bank", r"FINO"),
    ("Standard Chartered", r"STANDARD\s*CHARTERED"), ("HSBC", r"\bHSBC\b"), ("Citibank", r"CITIBANK"), ("DBS Bank", r"\bDBS\b"),
]

_MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE = re.compile(r"^\s*(\d{1,2})[/\-. ](\d{1,2}|[A-Za-z]{3})[/\-. ,]*(\d{2,4})\b")
_AMT = re.compile(r"(?<![\w.])-?\d{1,3}(?:,\d{2,3})*(?:\.\d{2})(?![\d])|(?<![\w.,])-?\d+\.\d{2}(?![\d])")
_OPENING = re.compile(r"opening\s*balance[^\d\-]*(-?[\d,]+\.\d{2})", re.I)

SALARY = re.compile(r"\bSAL(?:ARY)?\b|PAYROLL|SALARY\s*CREDIT|\bSAL\s*FOR\b|\bSAL/", re.I)
EMI = re.compile(r"\bNACH\b|\bACH\b|\bECS\b|\bEMI\b|LOAN|\bSI[-\s]|AUTO\s*DEBIT|AUTOPAY|MANDATE|BAJAJ\s*FIN|HOME\s*CREDIT|TATA\s*CAP|HDB\s*FIN", re.I)
BOUNCE = re.compile(r"RETURN|BOUNCE|INSUFF|RTN\b|DISHONOU?R|UNPAID|REJECT", re.I)
SAVINGS = re.compile(r"\bSIP\b|MUTUAL\s*FUND|\bMF\b|ZERODHA|GROWW|UPSTOX|\bFD\b|\bRD\b|\bPPF\b|\bNPS\b|INVEST|INSURANCE\s*PREM|LIC\b|SELF|OWN\s*ACC", re.I)
NON_INCOME = re.compile(r"\bREV(?:ERSAL)?\b|REFUND|CASHBACK|INTEREST|\bINT\.?\s*PD|SELF|OWN\s*ACC|FD\s*CLOS|LOAN\s*DISB", re.I)


class StatementError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _money(s: str) -> Decimal:
    return Decimal(s.replace(",", ""))


def _parse_date(m: re.Match) -> Optional[date]:
    d, mo, y = m.group(1), m.group(2), m.group(3)
    try:
        mon = int(mo) if mo.isdigit() else _MON[mo[:3].lower()]
        yr = int(y) + (2000 if len(y) == 2 else 0)
        return date(yr, mon, int(d))
    except Exception:
        return None


def extract_text(data: bytes, password: str = "") -> str:
    from pypdf import PdfReader
    try:
        r = PdfReader(io.BytesIO(data))
        if r.is_encrypted:
            if not password or not r.decrypt(password):
                raise StatementError("password_required", "This statement is password-protected. Enter the PDF password your bank gave you.")
        text = "\n".join((p.extract_text() or "") for p in r.pages[:120])
    except StatementError:
        raise
    except Exception:
        raise StatementError("unreadable", "We could not read this PDF. Download the statement again from your bank's net banking.")
    if len(text.strip()) < 80:
        raise StatementError("scanned", "This PDF is a scanned image. Please download the e-statement from net banking (not a photo or scan).")
    return text


def _rows(text: str) -> List[Dict[str, Any]]:
    """Groups lines into transactions: a row starts with a date; following lines without a date are narration."""
    rows: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for line in text.splitlines():
        m = _DATE.match(line)
        dt_ = _parse_date(m) if m else None
        if dt_:
            if cur:
                rows.append(cur)
            cur = {"date": dt_, "text": line[m.end():].strip()}
        elif cur is not None and line.strip():
            if re.search(r"page\s*\d+|statement\s*of\s*account|closing\s*balance|opening\s*balance", line, re.I):
                rows.append(cur)
                cur = None
            else:
                cur["text"] += " " + line.strip()
    if cur:
        rows.append(cur)
    return rows


def parse(text: str) -> Dict[str, Any]:
    bank = next((n for n, p in BANKS if re.search(p, text[:4000], re.I)), None)
    acct = re.search(r"(?:A/?C|Account)\s*(?:No\.?|Number)?\s*[:\-]?\s*[X*\d\s]*?(\d{4})\b", text[:4000], re.I)
    om = _OPENING.search(text)
    prev: Optional[Decimal] = _money(om.group(1)) if om else None
    tx: List[Dict[str, Any]] = []
    candidates = 0
    for r in _rows(text):
        amts = [m.group(0) for m in _AMT.finditer(r["text"])]
        if len(amts) < 2:
            continue
        candidates += 1
        bal = _money(amts[-1])
        if re.search(r"\b(?:Dr|DR)\s*$", r["text"]):  # balances printed with Dr are overdrawn
            bal = -abs(bal)
        narr = _AMT.split(r["text"])[0].strip()
        hit = None
        if prev is not None:
            for a in amts[:-1][::-1]:
                v = _money(a).copy_abs()
                if prev + v == bal:
                    hit = ("credit", v)
                    break
                if prev - v == bal:
                    hit = ("debit", v)
                    break
        if hit:
            tx.append({"date": r["date"], "narration": narr[:120], "type": hit[0], "amount": hit[1], "balance": bal})
        prev = bal
    if candidates < 5:
        raise StatementError("not_statement", "This doesn't look like a bank statement. Upload the account statement PDF from your bank.")
    # the first row has no previous balance unless an opening balance is printed; allow for it
    rate = len(tx) / max(candidates - (0 if om else 1), 1)
    if rate < 0.9:
        raise StatementError("unreconciled", "We could not match this statement's balances reliably, so we did not use it. "
                             "Please upload the PDF e-statement downloaded from net banking.")
    return {"bank": bank, "account_last4": acct.group(1) if acct else None, "transactions": tx, "reconciled_pct": round(rate * 100, 1)}


def _recurring(items: List[Dict[str, Any]], min_months: int = 2) -> List[Dict[str, Any]]:
    """Same amount (within ₹1) in at least `min_months` different months."""
    by_amt: Dict[int, set] = defaultdict(set)
    label: Dict[int, str] = {}
    for t in items:
        k = int(t["amount"])
        by_amt[k].add((t["date"].year, t["date"].month))
        label.setdefault(k, re.sub(r"\s+", " ", t["narration"])[:40])
    out = []
    for k, months in by_amt.items():
        if len(months) >= min_months:
            out.append({"monthly": k, "months": len(months), "label": label[k]})
    return sorted(out, key=lambda x: -x["monthly"])


def _full_month(key: str, tx: List[Dict[str, Any]]) -> bool:
    """True when the statement covers the whole month (it has transactions both before and after that month)."""
    y, m = map(int, key.split("-"))
    ds = [t["date"] for t in tx]
    lo, hi = min(ds), max(ds)
    return (lo.year, lo.month) < (y, m) < (hi.year, hi.month) or (lo.day <= 3 and (lo.year, lo.month) == (y, m) and (hi.year, hi.month) > (y, m))


def summarise(parsed: Dict[str, Any]) -> Dict[str, Any]:
    tx = parsed["transactions"]
    if not tx:
        raise StatementError("empty", "No transactions found in this statement.")
    months = sorted({(t["date"].year, t["date"].month) for t in tx})
    credits = [t for t in tx if t["type"] == "credit"]
    debits = [t for t in tx if t["type"] == "debit"]
    sal = [t for t in credits if SALARY.search(t["narration"]) and t["amount"] >= 5000]
    monthly_sal: Dict[tuple, Decimal] = defaultdict(Decimal)
    for t in sal:
        monthly_sal[(t["date"].year, t["date"].month)] += t["amount"]
    salary = int(statistics.median(monthly_sal.values())) if len(monthly_sal) >= 2 else None
    emis = [x for x in _recurring([t for t in debits if EMI.search(t["narration"]) and not BOUNCE.search(t["narration"])]) if x["monthly"] >= 500]
    bounces = [t for t in tx if BOUNCE.search(t["narration"]) and t["type"] == "debit" and t["amount"] <= 1500]
    inflow: Dict[str, int] = defaultdict(int)
    outflow: Dict[str, int] = defaultdict(int)
    for t in credits:
        if not NON_INCOME.search(t["narration"]):
            inflow[t["date"].strftime("%Y-%m")] += int(t["amount"])
    emi_amts = {e["monthly"] for e in emis}
    lifestyle: Dict[str, int] = defaultdict(int)
    for t in debits:
        k = t["date"].strftime("%Y-%m")
        outflow[k] += int(t["amount"])
        # lifestyle spend = everything going out except EMIs/loan debits and money moved to savings or own accounts
        if int(t["amount"]) in emi_amts and EMI.search(t["narration"]):
            continue
        if SAVINGS.search(t["narration"]):
            continue
        lifestyle[k] += int(t["amount"])
    # only whole months count (a statement that starts or ends mid-month would understate spending)
    full = [k for k in lifestyle if _full_month(k, tx)]
    monthly_lifestyle = int(statistics.median([lifestyle[k] for k in full])) if full else None
    first, last = tx[0]["date"], tx[-1]["date"]
    return {
        "bank": parsed["bank"], "account_last4": parsed["account_last4"],
        "from": min(first, last).isoformat(), "to": max(first, last).isoformat(), "months": len(months),
        "transactions": len(tx), "reconciled_pct": parsed["reconciled_pct"],
        "monthly_salary": salary, "salary_months": len(monthly_sal),
        "emi_debits": [{"label": e["label"], "monthly": e["monthly"], "months": e["months"]} for e in emis],
        "emi_total": sum(e["monthly"] for e in emis),
        "bounces": len(bounces),
        "inflow_by_month": dict(sorted(inflow.items())), "outflow_by_month": dict(sorted(outflow.items())),
        "lifestyle_by_month": dict(sorted(lifestyle.items())), "monthly_lifestyle": monthly_lifestyle, "lifestyle_months": len(full),
        "avg_balance": int(statistics.mean(int(t["balance"]) for t in tx)),
        "min_balance": int(min(t["balance"] for t in tx)),
    }


def read(data: bytes, password: str = "") -> Dict[str, Any]:
    return summarise(parse(extract_text(data, password)))
