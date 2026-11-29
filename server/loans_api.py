"""Loan advisor: eligibility from the user's own data, step-by-step questions, bank statements, app/web channel tracking.

Routes (mobile router, prefix /api/m):
  GET    /loans/eligibility?product=&amount=   next question, or offers computed from the user's data
  POST   /loans/answer                          save one answer (profile) and return the next step
  POST   /statements/upload                     bank statement PDF -> reconciled summary (encrypted at rest)
  GET    /statements/latest                     the latest summary
  DELETE /statements                            delete every saved statement summary
Public:
  GET    /api/v1/logos/{slug}.png               lender logos served from Fikarta's own server
  GET    /api/v1/get-app?src=                   counted redirect to the Play Store (no personal data)

Nothing here sends data to the AI model: offers, budgets and replies are computed in Python.
"""
from __future__ import annotations

import json
import logging
import pathlib
import re
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

import bank_statement
import eligibility
import user_profile
from mobile_api import _read_upload, audit, current_user, db, dec, enc, latest_report, now, router

log = logging.getLogger("fikarta.loans")
public = APIRouter()
LOGOS = pathlib.Path(__file__).with_name("static") / "logos"
PLAY_URL = "https://play.google.com/store/apps/details?id=com.fikarta.fikarta"


def init(c):
    import mobile_api
    mobile_api._m11_loans(c)


def _ensure(c):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='loan_applications'").fetchone():
        init(c)
        c.commit()


# ---------------------------------------------------------------- data access

def latest_statement(c, uid: int) -> Optional[Dict[str, Any]]:
    _ensure(c)
    r = c.execute("SELECT summary_enc FROM bank_statements WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    return json.loads(dec(r["summary_enc"])) if r else None


def told(c, uid: int) -> Dict[str, Any]:
    return {k: v["value"] for k, v in user_profile.current(c, uid).items()}


def _consent(c, u, purpose: str) -> bool:
    from mobile_privacy import consent_state
    return bool(consent_state(c, u).get(purpose))


def _lang(u, text: str = "") -> str:
    import ai_assistant
    return ai_assistant.reply_language(text or "", u["language"] or "en")


def step(c, u, product: str, amount: Optional[int] = None, lang: str = "english") -> Tuple[str, Dict[str, Any]]:
    """The next thing to show: a question card, or offer cards with the budget and advice."""
    rep = latest_report(c, u["id"], raw=True)
    st = latest_statement(c, u["id"])
    t = told(c, u["id"])
    need = eligibility.missing_inputs(product, rep, t, st)
    if need:
        return eligibility.ask_action(need[0], lang, rep, t, product)
    res = eligibility.match(product, rep, t, st, amount=amount)
    res["sources"] = ([{"label": f"Your {rep.get('bureau') or 'bureau'} report", "kind": "report", "date": rep.get("report_date")}]
                      + ([{"label": f"Your {st.get('bank') or 'bank'} statement ({st['from']} to {st['to']})", "kind": "statement"}] if st else [])
                      + ([{"label": "Details you told Fikarta", "kind": "profile"}] if t else []))
    return eligibility.reply_text(res, lang), {"type": "offers", **res}


# ---------------------------------------------------------------- chat hook

def chat_step(c, u, message: str, web: bool) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Called by /ai/chat before the model. Handles loan requests, answers to the loan questions, and questions about the
    user's own money flow (answered exactly from their bank statement)."""
    _ensure(c)
    lang = _lang(u, message)
    import statement_qa
    if statement_qa.is_money_question(message) and eligibility.detect_loan_intent(message) is None:
        if web:
            msg = {"english": "Spending and money-flow questions are answered from your bank statement in the Fikarta app. Get the app, sign in "
                              "with the same account and upload your statement there.",
                   "hinglish": "Kharche aur money flow ke sawal Fikarta app mein aapke bank statement se answer hote hain. App download karke "
                               "isi account se sign in karein aur wahan statement upload karein.",
                   "hindi": "खर्च और पैसों के हिसाब के सवाल Fikarta ऐप में आपके बैंक स्टेटमेंट से दिए जाते हैं। ऐप डाउनलोड करके इसी अकाउंट से साइन इन करें और वहाँ स्टेटमेंट अपलोड करें।"}
            return msg.get(lang, msg["english"]), {"type": "get_app", "url": "/api/v1/get-app?src=web_chat_statement"}
        st = latest_statement(c, u["id"])
        if not st:
            return statement_qa.ASK_UPLOAD.get(lang, statement_qa.ASK_UPLOAD["english"]), {"type": "upload_statement"}
        return statement_qa.answer(message, st, lang), {"type": "statement_answer"}
    product = eligibility.detect_loan_intent(message)
    flow = c.execute("SELECT product, amount FROM loan_flows WHERE user_id=?", (u["id"],)).fetchone()
    if product is None and flow is None:
        return None
    if web:
        msg = {"english": "Personal loan offers, matched to your report and budget, are in the Fikarta app. Get the app and sign in "
                          "with the same account: your report is already there.",
               "hinglish": "Aapki report aur budget ke hisaab se loan offers Fikarta app mein hain. App download karke isi account se "
                           "sign in karein: aapki report wahan pehle se hai.",
               "hindi": "आपकी रिपोर्ट और बजट के हिसाब से लोन ऑफ़र Fikarta ऐप में हैं। ऐप डाउनलोड करके इसी अकाउंट से साइन इन करें: आपकी रिपोर्ट वहाँ पहले से है।"}
        return msg.get(lang, msg["english"]), {"type": "get_app", "url": "/api/v1/get-app?src=web_chat_loan"}
    amount = None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(lakh|lac|l\b|k\b|thousand|crore|cr\b)?", message or "", re.I)
    if m and product:
        amount = user_profile._money(m.group(0))
        if amount is not None and amount < 1000:
            amount = None
    if product:
        purpose = eligibility.detect_purpose(message)
        upd = {}
        if purpose:
            upd["loan_purpose"] = purpose
        if amount:
            upd["loan_amount_needed"] = amount
        if upd:
            user_profile.upsert(c, u["id"], upd, "chat", now())
        c.execute("INSERT INTO loan_flows(user_id,product,amount,started_at,updated_at) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(user_id) DO UPDATE SET product=excluded.product, amount=excluded.amount, updated_at=excluded.updated_at",
                  (u["id"], product, amount, now(), now()))
    else:
        product, amount = flow["product"], flow["amount"]
        # a typed answer to the pending question
        rep = latest_report(c, u["id"], raw=True)
        need = eligibility.missing_inputs(product, rep, told(c, u["id"]), latest_statement(c, u["id"]))
        if not need:
            c.execute("DELETE FROM loan_flows WHERE user_id=?", (u["id"],))
            return None
        field = need[0]
        value = _match_answer(field, message)
        if value is None:
            c.execute("DELETE FROM loan_flows WHERE user_id=?", (u["id"],))  # the user moved on to something else
            return None
        user_profile.upsert(c, u["id"], {field: value}, "chat", now())
    reply, action = step(c, u, product, amount, lang)
    if action.get("type") == "offers":
        c.execute("DELETE FROM loan_flows WHERE user_id=?", (u["id"],))
    return reply, action


def _match_answer(field: str, text: str) -> Optional[str]:
    t = (text or "").strip().lower()
    if field in ("monthly_income", "monthly_expenses", "missing_emis"):
        m = re.search(r"\d[\d,]*(?:\.\d+)?\s*(?:lakh|lac|l|k|thousand|crore|cr)?", t)
        if not m:
            return "0" if field == "missing_emis" and re.search(r"\b(?:none|nil|zero|nahi|no)\b", t) else None
        ok, v = user_profile.validate(field, m.group(0))
        return v if ok else None
    if field == "employment_type":
        for k, pat in (("salaried", r"salar|naukri|job|service"), ("self-employed", r"self"), ("business owner", r"business|dukaan|shop"),
                       ("freelancer", r"freelanc")):
            if re.search(pat, t):
                return k
        return None
    if field == "loan_urgency":
        if re.search(r"today|now|urgent|turant|abhi|this\s*week|jaldi", t):
            return "now"
        if re.search(r"month|mahine", t):
            return "month"
        if re.search(r"wait|flexib|ruk|baad|later", t):
            return "flexible"
        return None
    if field == "loan_purpose":
        return eligibility.detect_purpose(t)
    return None


# ---------------------------------------------------------------- endpoints

@router.get("/loans/eligibility")
def loans_eligibility(product: str = "personal_loan", amount: Optional[int] = None, u=Depends(current_user)):
    if product not in eligibility.PRODUCTS:
        raise HTTPException(400, "Unknown loan type")
    c = db()
    try:
        reply, action = step(c, u, product, amount, _lang(u))
        return {"reply": reply, "action": action}
    finally:
        c.close()


class AnswerIn(BaseModel):
    field: str = Field(max_length=40)
    value: str = Field(max_length=60)
    product: str = Field("personal_loan", max_length=40)


@router.post("/loans/answer")
def loans_answer(body: AnswerIn, u=Depends(current_user)):
    if body.product not in eligibility.PRODUCTS:
        raise HTTPException(400, "Unknown loan type")
    if body.field not in ("loan_purpose", "loan_urgency", "employment_type", "monthly_income", "monthly_expenses", "missing_emis"):
        raise HTTPException(400, "Unknown question")
    c = db()
    try:
        ok, v = user_profile.validate(body.field, body.value)
        if not ok:
            raise HTTPException(422, "Please check that answer and try again.")
        user_profile.upsert(c, u["id"], {body.field: v}, "app", now())
        lang = _lang(u)
        reply, action = step(c, u, body.product, None, lang)
        c.execute("INSERT INTO chat_messages(user_id,role,content,at,citations,suggestions,action) VALUES(?,?,?,?,?,?,?)",
                  (u["id"], "assistant", reply, now(), "[]", "[]", json.dumps(action, ensure_ascii=False)))
        audit(c, u["id"], "loan_answer", body.field)
        c.commit()
        return {"reply": reply, "action": action}
    finally:
        c.close()


class ApplyIn(BaseModel):
    slug: str = Field(max_length=60)
    product: str = Field(max_length=40)
    amount: Optional[int] = Field(None, ge=1000, le=1_000_000_000)


@router.post("/loans/apply")
def loans_apply(body: ApplyIn, u=Depends(current_user)):
    """The user chose a lender: Fikarta records the application (to track and follow up) and sends the user to the
    lender's own official page to complete it. Fikarta never applies or shares data with the lender by itself."""
    row = next((o for o in eligibility.load_offers() if o["slug"] == body.slug and o["product"] == body.product), None)
    if row is None:
        raise HTTPException(404, "This lender does not offer that loan in Fikarta's list")
    c = db()
    try:
        _ensure(c)
        c.execute("INSERT INTO loan_applications(user_id,lender,slug,product,amount,status,source_url,at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (u["id"], row["lender"], row["slug"], row["product"], body.amount, "started", row["source_url"], now(), now()))
        app_id = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        label = eligibility.PRODUCTS[row["product"]]["label"].lower()
        msg = (f"Your {label} application with {row['lender']} has started. Finish it on {row['lender']}'s own website; "
               f"I'll keep it in your applications so you can track it here.")
        action = {"type": "application", "id": app_id, "lender": row["lender"], "slug": row["slug"], "product": row["product"],
                  "amount": body.amount, "status": "started", "url": row["source_url"], "logo": f"/api/v1/logos/{row['slug']}.png"}
        c.execute("INSERT INTO chat_messages(user_id,role,content,at,citations,suggestions,action) VALUES(?,?,?,?,?,?,?)",
                  (u["id"], "assistant", msg, now(), "[]", "[]", json.dumps(action, ensure_ascii=False)))
        audit(c, u["id"], "loan_apply", f"{row['slug']}:{row['product']}")
        c.commit()
        return {"reply": msg, "action": action}
    finally:
        c.close()


@router.get("/loans/applications")
def loans_applications(u=Depends(current_user)):
    c = db()
    try:
        _ensure(c)
        return [dict(r) for r in c.execute("SELECT id,lender,slug,product,amount,status,source_url,at FROM loan_applications "
                                           "WHERE user_id=? ORDER BY id DESC LIMIT 50", (u["id"],))]
    finally:
        c.close()


class AppStatusIn(BaseModel):
    status: str = Field(pattern="^(started|submitted|approved|rejected|disbursed|cancelled)$")


@router.put("/loans/applications/{app_id}")
def loans_application_status(app_id: int, body: AppStatusIn, u=Depends(current_user)):
    c = db()
    try:
        _ensure(c)
        n = c.execute("UPDATE loan_applications SET status=?, updated_at=? WHERE id=? AND user_id=?", (body.status, now(), app_id, u["id"])).rowcount
        if not n:
            raise HTTPException(404, "Application not found")
        c.commit()
        return {"id": app_id, "status": body.status}
    finally:
        c.close()


@router.post("/statements/upload")
async def upload_statement(request: Request, u=Depends(current_user)):
    c = db()
    try:
        _ensure(c)
        if not _consent(c, u, "bank_statement"):
            raise HTTPException(403, "consent_required")
        n = c.execute("SELECT COUNT(*) FROM bank_statements WHERE user_id=? AND at>=date('now','-1 day')", (u["id"],)).fetchone()[0]
        if n >= 10:
            raise HTTPException(429, "You have uploaded many statements today. Please try again tomorrow.")
    finally:
        c.close()
    form, data = await _read_upload(request)
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "Upload the bank statement as a PDF downloaded from net banking.")
    try:
        s = bank_statement.read(data, (form.get("password") or "").strip())
    except bank_statement.StatementError as e:
        raise HTTPException(422 if e.code == "password_required" else 400, e.code if e.code == "password_required" else e.message)
    c = db()
    try:
        c.execute("INSERT INTO bank_statements(user_id,bank,account_last4,period_from,period_to,summary_enc,at) VALUES(?,?,?,?,?,?,?)",
                  (u["id"], s["bank"], s["account_last4"], s["from"], s["to"], enc(json.dumps(s)), now()))
        audit(c, u["id"], "statement_uploaded", f"{s['bank']}:{s['months']}m:{s['reconciled_pct']}%")  # no amounts in the audit log
        c.commit()
        return s
    finally:
        c.close()


@router.get("/statements/latest")
def statement_latest(u=Depends(current_user)):
    c = db()
    try:
        s = latest_statement(c, u["id"])
        if not s:
            raise HTTPException(404, "No bank statement yet")
        return s
    finally:
        c.close()


@router.delete("/statements")
def statement_delete(u=Depends(current_user)):
    c = db()
    try:
        _ensure(c)
        n = c.execute("DELETE FROM bank_statements WHERE user_id=?", (u["id"],)).rowcount
        audit(c, u["id"], "statement_deleted", str(n))
        c.commit()
        return {"deleted": n}
    finally:
        c.close()


# ---------------------------------------------------------------- channels: who uses the app, who uses the web

def note_client(u, client: Optional[str]):
    """Records the first app use. A user who signed up on the website and later signs in on the app is a conversion."""
    if not client or not client.lower().startswith("app"):
        return
    if u["first_app_at"] if "first_app_at" in u.keys() else None:
        return
    c = db()
    try:
        _ensure(c)
        r = c.execute("SELECT origin, first_app_at FROM users WHERE id=?", (u["id"],)).fetchone()
        if r is None or r["first_app_at"]:
            return
        conv = now() if (r["origin"] or "") == "web" else None
        c.execute("UPDATE users SET first_app_at=?, app_converted_at=COALESCE(app_converted_at, ?) WHERE id=?", (now(), conv, u["id"]))
        if conv:
            audit(c, u["id"], "web_to_app", "first app sign-in")
        c.commit()
    finally:
        c.close()


@public.get("/api/v1/get-app")
def get_app(src: str = "web"):
    c = db()
    try:
        _ensure(c)
        c.execute("INSERT INTO app_get_clicks(src,at) VALUES(?,?)", (re.sub(r"[^a-z0-9_]", "", src.lower())[:40] or "web", now()))
        c.commit()
    finally:
        c.close()
    return RedirectResponse(PLAY_URL, status_code=302)


@public.get("/api/v1/logos/{slug}.png")
def logo(slug: str):
    if not re.fullmatch(r"[a-z0-9-]{2,60}", slug):
        raise HTTPException(404)
    p = LOGOS / f"{slug}.png"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})


def channel_stats(c) -> Dict[str, Any]:
    _ensure(c)
    q = lambda sql: c.execute(sql).fetchone()[0]  # noqa: E731
    web = q("SELECT COUNT(*) FROM users WHERE origin='web'")
    conv = q("SELECT COUNT(*) FROM users WHERE origin='web' AND app_converted_at IS NOT NULL")
    return {
        "app_signups": q("SELECT COUNT(*) FROM users WHERE COALESCE(origin,'app')='app'"),
        "web_signups": web, "web_to_app": conv, "web_only": web - conv,
        "conversion_pct": round(conv / web * 100, 1) if web else None,
        "avg_days_to_convert": c.execute("SELECT ROUND(AVG(julianday(app_converted_at)-julianday(created_at)),1) FROM users "
                                         "WHERE origin='web' AND app_converted_at IS NOT NULL").fetchone()[0],
        "get_app_clicks": {r["src"]: r["n"] for r in c.execute("SELECT src, COUNT(*) n FROM app_get_clicks GROUP BY src")},
    }
