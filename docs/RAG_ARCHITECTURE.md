# Fikarta AI: retrieval-augmented architecture

This document records how Fikarta AI is built and why. It is the reference for anyone changing the
assistant, the user data store or the bureau integration. Code lives in `server/`; tests in `tests/mobile/`.

## 1. Goals and non-negotiables

| Goal | How it is met |
|---|---|
| Answers about the user's own credit are exact | Numbers come only from deterministic code (credit engine, change engine), passed to the model as FACTS. The model never calculates. |
| The assistant knows the user, now and over time | Per-user document store (latest data + every earlier report + month-to-month changes + account histories) and long-term memory. |
| Every claim is traceable | Mandatory citations: `[U#]` for the user's own records, `[S#]` for guides/RBI texts. Invalid markers are stripped. Every turn writes a trace. |
| Users never see each other's data | `user_id` filter in SQL is the only path to candidates; tested. |
| Personal identifiers never reach the AI provider | Documents are built without name/PAN/phone/email/account numbers; the user's message is scrubbed before any model call. |
| Unknown is never zero | Missing bureau values stay `None` everywhere: mapper, engine, change engine, documents, prompts. |
| Fits the server | 2 vCPU / ~1 GB RAM: lexical retrieval with inverted index and caching; no in-process embedding model. |

## 2. Data sources

1. **Credit report snapshots** (`reports` table). Every saved report is a full, immutable snapshot:
   CRIF fetched through Surepass (`surepass_crif.py`, `bureau_fetch.py`), uploaded PDF/CRIF JSON, or manual entry.
   Bureau data changes monthly; each new fetch adds a snapshot, nothing is overwritten (up to 24 used).
2. **User activity in Fikarta**: plan steps, tracked loans and cards, recorded payments, disputes, score history.
3. **Long-term memory** (`user_memories`): durable facts the user stated in chat.
4. **Knowledge base**: Fikarta guides/articles (`db/fikarta.db`) and official RBI pages (`db/official_kb.db`,
   refreshed monthly by `scripts/ingest_official.py` into an untracked live copy).
5. **Usage events** (`app_events`, optional consent): screens/tools used, for personalising the app.
   Never sent to the AI provider.

## 3. Pipeline for one chat turn (`mobile_api.chat`)

```
user message
  -> consent check (ai_chat)
  -> scrub identifiers (user_rag.scrub)                       PAN/phone/email/Aadhaar/account numbers masked
  -> sync user documents (user_rag.sync_user_docs)            idempotent; hash per document; stale deleted
  -> exact change facts (report_history.change_facts)          latest vs previous snapshot, computed in code
  -> query rewrite + keywords (ai_assistant.rewrite_query)     fast model, JSON, fail-soft
  -> retrieve user context (user_rag.retrieve)                 BM25 + intent boosts + time awareness, RRF over query variants
  -> retrieve guides (ai_assistant.search_sources)             inverted-index BM25, RRF over query variants, cached
  -> generate (ai_assistant.answer)                            FACTS + USER CONTEXT [U#] + SOURCES [S#]; strict rules
  -> validate citations, store messages, write trace
  -> after response: extract memories from the user's own words (background task)
```

### 3.1 User document store (`user_rag.py`, table `user_docs`)

One small document per item, each with `doc_type`, `title`, `text` and JSON `meta`:

| doc_type | Content | Example meta |
|---|---|---|
| `report` | latest report summary | bureau, report_date, score, source |
| `account` | each account on the latest report | lender, type, status, opened, card |
| `enquiries` | hard enquiries list | count, last_6m |
| `factor` | each score factor with grade and guidance | factor, grade |
| `error` | possible report errors | lender, severity |
| `report_old` | each earlier report summary | report_date, is_latest=false |
| `change` | each month-to-month change | from, to, kind, old, new, delta |
| `account_history` | one account across months | lender, type, points |
| `history` | score by month | points |
| `plan`, `tracked_loan`, `tracked_card`, `payments`, `dispute` | Fikarta activity | as relevant |

Sync runs at the start of every chat turn. Each document's content hash is compared with the stored one, so
unchanged documents are not rewritten and removed ones are deleted. This avoids missed update hooks: whatever
changed (new report, paid EMI, closed dispute) is reflected on the next question.

### 3.2 Time awareness (`report_history.py`)

- Accounts are matched across snapshots by masked account number, otherwise lender + type + open date.
- `diff(prev, cur)` produces exact events: score, card usage, new/closed/disappeared accounts, status changes,
  balance and overdue changes (thresholded), new late months, new enquiries. A value that appears or disappears
  is described as such, never as a jump from or to zero.
- The latest change set is added to FACTS, so "why did my score drop" is answered from computed changes.
- Retrieval detects time questions (change, last month, before, since, month names, Hindi equivalents).
  Time questions boost `change` first, then history; other questions down-weight history so the latest month
  wins.
- `GET /api/m/credit/changes` exposes the same timeline to the app.

### 3.3 Retrieval

- **User store**: BM25 over the user's documents and memories (tens to a few hundred items), intent boosts
  (card, loan, enquiry, late payment, score, errors, plan, history), time awareness, small prior for memories,
  reciprocal-rank fusion across query variants (original, rewritten, keywords). The latest report summary is
  always included as an anchor without displacing better matches.
- **Knowledge base**: BM25 with a prebuilt inverted index (term -> postings), precomputed IDF, official RBI
  texts boosted x1.25, results fused across query variants and cached (bounded, cleared on rebuild).
  Measured: 7.7 ms -> 2.4 ms per uncached search on a dev PC; cached repeats are sub-millisecond.
- **Why not embeddings yet**: a local embedding model needs more memory than the 1 GB server has, and an
  external embeddings API would add another processor of user data. Query rewriting and keyword expansion give
  much of the semantic recall. The store keeps documents small and typed so a vector column can be added later
  (bigger instance or an approved embeddings provider) without changing the pipeline.

### 3.4 Generation rules (`ai_assistant.build_messages`)

- FACTS (structured, plain-English keys) are the only source of the user's numbers; FACTS beat USER CONTEXT.
- Every sentence using the user's records ends with `[U#]`; every rule or general fact with `[S#]`.
- No eligibility/approval/rate predictions; never recommend taking new credit; no markdown; Hindi when chosen.
- Provider: Groq `openai/gpt-oss-120b`, retry on rate limit, fallback `gpt-oss-20b`, fails closed (503).

### 3.5 Long-term memory (`user_memories`)

- Extracted after the reply, from the user's own message only (never the assistant's reply), by the fast model
  with a strict JSON schema: kinds goal, plan, situation, preference, concern.
- PII filter rejects PAN, phone, email, Aadhaar-like and long numbers, OTP/password/CVV/PIN mentions.
- De-duplicated by token overlap (near-duplicates refresh the existing memory), capped at 60 per user.
- User control: `GET/DELETE /api/m/ai/memories` and the "What Fikarta AI remembers" screen.

### 3.6 Traces (`rag_traces`)

Per turn: query length, whether it was rewritten, retrieved document keys with scores, knowledge-base URLs,
model, provider, latency and outcome. Never document text or the message. Kept 90 days (`scripts/retention.py`).

## 4. Bureau data (CRIF via Surepass)

- Request uses only the PAN and name on the account; PAN locked after a fetch; one PAN per account
  (released when an account is deleted). Explicit consent per pull, digest stored.
- Limits: one successful fetch per `SUREPASS_COOLDOWN_DAYS` (30), 3 attempts/day, daily cap across users.
- Mapper: Indian-grouped amounts read exactly, DD-MM-YYYY dates, DPD history to late months, secondary matches
  excluded and reported, score from the bureau's score block.
- The raw response is never stored; only the mapped report and the response *shape* (field paths and value
  types, no values) for checking the mapping against what Surepass really sends.
- Monthly refresh: `scripts/refresh_reminder.py` notifies users when a fresh report can be fetched. Fikarta never
  fetches without the user's tap and consent.

## 5. Privacy and lawful data use (DPDP Act 2023, RBI digital lending guidelines)

- Purpose-bound consents: credit_report (183 days), reminders, ai_chat, analytics, marketing. Each has a notice
  text; a digest of the exact notice is stored with every consent.
- Not collected, by design: contacts, SMS, call logs, files/media, precise location, or any data without a stated
  purpose. RBI's digital lending guidelines bar lending-related apps from these phone resources.
- IP address: only in the security audit log, not in analytics or AI data.
- Withdrawals and erasure: turning off ai_chat deletes chats, memories, user documents and traces; turning off
  analytics deletes usage events; credit-data erasure clears reports and the AI store; account deletion cascades.
- Export (`/api/m/me/export`) includes memories, user documents, traces and usage events.

## 6. Operations

- Nightly backups of all databases + the encryption key (`scripts/backup_db.sh`), health check every 2 minutes,
  monthly RBI refresh, daily refresh reminders and retention (`deploy/fikarta.cron`).
- Tests: `tests/mobile/test_rag.py` (store, isolation, relevance, memory, end-to-end, privacy),
  `test_history.py` (exact diffs, unknown handling, time-aware retrieval, scrubbing, index equivalence, usage
  events), `test_bureau_fetch.py` (mapping, consent, PAN lock, limits). The suite also runs on the production
  server in an isolated copy before release.

## 7. Next upgrades (need resources or decisions)

1. Dense embeddings + hybrid search: needs a 2 GB+ instance or an approved embeddings provider.
2. Mobile OTP before bureau fetch (needs an SMS provider) to prove the number belongs to the user.
3. Offline evaluation set of real (consented, anonymised) questions with expected documents, run in CI.
4. Move from SQLite to PostgreSQL when concurrent users grow; the store's schema maps directly.

## 8. Additions (27 Nov 2026)

### 8.1 Customer details from chat (`user_profile.py`, table `user_profile_facts`)
The fast model extracts structured details from the user's own message (never the assistant's reply):
monthly income, employment type, employer, industry, city, dependents, housing, rent, other EMIs, savings.
Every value is validated in code (types, ranges, enums; identifiers rejected). Values are versioned
(`valid_from`/`valid_to`), so a raise or a move keeps the earlier value with dates. The assistant receives them
in FACTS as "Details the user told Fikarta (self-reported, not verified)". Users view, correct and delete them
(`/api/m/ai/profile`, "What Fikarta AI remembers"). Money amounts are kept out of free-text memories.

### 8.2 Answer format
Markdown: a one-line answer, bullets, numbered steps, tables (at most 4 columns) for comparisons; rendered in
the app with kit colours, no bold, horizontally scrollable tables. `fix_tables` repairs a missing header divider.

### 8.3 Figure check (`grounding.py`)
Every rupee amount in a draft must come from FACTS, USER CONTEXT, SOURCES or the user's own messages, or be
simple arithmetic on them (10-60%, /12, x12, sums and differences). Earlier assistant replies are not a source,
so a wrong figure cannot be repeated. Amounts presented as estimates must match a real figure exactly.
Ungrounded draft -> one rewrite with a correction; still ungrounded -> the offending lines are removed.
The outcome is recorded in the trace (`answered`, `answered_retried`, `answered_trimmed`).

### 8.4 Model fallback
Groq `gpt-oss-120b` (retry, then `gpt-oss-20b`) -> Google Gemini `gemini-3.5-flash` (then `gemini-2.5-flash`)
when Groq fails; optional JSON steps fall back the same way. Gemini thinking is kept low so answers are never
truncated; truncated or blocked responses are never shown. Keys only in the server `.env`; the privacy notice
names both processors.

### 8.5 Profile completeness and team accounts
`GET /api/m/profile/completeness` drives the Home checklist (name as on PAN, PAN, mobile, credit consent,
report, work and income, Fikarta AI). `scripts/create_user.py` creates team accounts with a hidden password
prompt; such users accept the privacy notice and Terms themselves on first login (`/api/m/privacy/accept-terms`).

### 8.6 Exact website data, answer style and scope (28 Nov 2026)
- `site_data.py` spots the entities a question names - city, one or two lenders, loan type, loan amount, salary,
  loan app - and turns the matching rows of the website database (cities, lenders, comparisons, loan_amounts,
  salaries, loan-type calculators, loan_apps) into "Fikarta data" sources with exact figures. They are placed
  first in SOURCES, so answers like "personal loan in Delhi" or "Axis Bank vs HDFC Bank" quote the database.
- Style: friendly, plain words, answer only what was asked (usually under 90 words); ask ONE short question when
  a needed detail is missing. Details the user gives (income, loan amount needed, purpose, city, ...) are saved
  to the versioned profile and used next time.
- Scope: only credit, loans, cards, EMIs, RBI rules, loan apps and Fikarta features; other topics get a one-line
  polite refusal. A deterministic guard answers requests for internals (prompt, keys, providers) or other
  people's data with a fixed reply before any model call. Per-user retrieval stays filtered by user_id.

### 8.7 Personal identifiers and the in-chat report fetch (28 Nov 2026)
- **Personal-ID guard** (`ai_assistant._ID_ASK`): questions like "what is my PAN / phone / Aadhaar / password / OTP / account or card number" get a fixed reply ("I don't have access to your PAN…"). This runs in `mobile_api.chat` before any retrieval or provider check, so the model is never called and the value is never shown.
- **In-chat fetch form**: when the user asks for their score and has no saved report, `chat` returns `action: {type: "fetch_report", needs, prefill, consent_text}` instead of calling the model. `needs` lists only what is missing (`pan` if none saved, `name` if empty, then `mobile`, `consent`). The app shows input boxes in the chat; submitting calls `PUT /api/m/me` (PAN stored encrypted, once; `consent_bureau`) and then `POST /api/m/credit/fetch`. Nothing typed in the form goes to `/chat` or the model. `GET /chat` re-attaches the action to the last prompt until a report exists.
- **Chat log masking**: the user message is stored after `user_rag.scrub`, so a PAN or phone typed into chat is never kept in `chat_messages`.
- Tests: `tests/mobile/test_chat_fetch.py`.

### 8.8 One bureau format, full detail, hybrid retrieval (28 Nov 2026)
- **One format for every bureau** (`bureau_formats.py`): `map_any(raw)` detects Experian (`credit_report.CAIS_Account`) or CRIF B2C (`B2C-REPORT`) and returns the same draft. Beyond score/accounts/enquiries it keeps per account: EMI, interest rate, tenure, last payment date and amount, reported/closed dates, collateral, settlement, written-off amount, suit filed, ownership and up to 36 months of payment history (`{month, dpd, asset}`); enquiries with amount and `kind` (credit / non-credit); the bureau's own totals; the bureau's score reasons; and a profile without identifiers (age, gender, city, state, employment, stated income). Unknown codes stay raw; blank stays None.
- **Identifiers never enter the draft**: no name, PAN, phone, email, address lines or full account numbers (masked to last 4). `identity(raw)` reads them only to match the report to the account holder.
- **Raw report kept, encrypted**: `bureau_raw` (Fernet, same key as PAN) holds the complete bureau response for the user's own fetches. Never sent to the AI. Erased with credit data and on account deletion.
- **Chunks** (`user_rag._report_docs`): summary, bureau totals, bureau score reasons, profile, one chunk per account, one per account's month-by-month payments, enquiries in groups of 15. Every chunk has metadata `bureau, report_date, report_id, is_latest` plus type-specific keys. The latest report of each other bureau is indexed too (`bureau:<name>:...`), so CRIF and Experian answers sit side by side.
- **Embeddings** (`embeddings.py`): `gemini-embedding-001`, 768 dimensions, normalised, stored in the same row as the chunk (`user_docs.vec`, `vec_model`), embedded once per content hash, only for users with AI chat on; text is scrubbed again before embedding. A local model was considered and rejected for now: the server has ~900 MB RAM.
- **Hybrid retrieval**: BM25 + intent boosts per query variant, plus one dense ranking (cosine of the standalone query vs this user's chunk vectors, threshold 0.35), fused by reciprocal rank. The SQL `user_id` filter is applied before both, so vectors cannot cross users. If embeddings fail, retrieval is BM25 only.
- **Facts for grounding** now include the new account fields, bureau totals, score reasons and profile, so figures the AI states can be checked.
- **Import tool**: `scripts/import_bureau_json.py --email --file [--own]`. Default loads a report de-identified (demo/team data; account login, phone and PAN untouched; raw not stored). `--own` requires the report PAN to match the account and keeps the raw report encrypted.
- Tests: `tests/mobile/test_bureau_formats.py` (synthetic Experian fixture `tests/fixtures/experian_synthetic.json`).

### 8.9 Every field of every report (28 Nov 2026)
- **Stored**: every report keeps its complete field set in `bureau_raw` (encrypted). The holder's own fetch (`/credit/fetch`, import `--own`) keeps the bureau response exactly; de-identified imports keep `bureau_formats.sanitize(raw)`: every field except identity.
- **Identity removed before anything reaches the AI** (`sanitize`; the account holder's own name is kept, see below): whole identity blocks (applicant details, addresses, phones, emails, IDs, holder details, name variations) and any key whose name marks it as an identifier (PAN, phone, email, address parts, PIN code, date of birth, passport/voter/licence/ration/UID, account/report/reference/registration/chassis/engine numbers, IDs). String values are scrubbed again for PAN, phone, email, Aadhaar and long numbers. Gender and age are kept.
- **Every remaining field is searchable** (`bureau_formats.field_sections` → `user_rag._field_docs`): readable `Section > Field: value` lines, grouped per section and per account, chunked at ~1400 characters, doc type `bureau_field`, metadata `bureau, report_id, section, index, lender, part`. Embedded like every other chunk. In keyword ranking they sit slightly below the curated chunks (x0.8), so curated answers come first and raw fields fill in details (monthly balances, amounts paid, bureau attributes, trends).
- Built from the latest stored report per bureau; refreshed on every chat turn by content hash (unchanged chunks are not rewritten or re-embedded).
- Import: `scripts/import_bureau_json.py --attach-raw` stores the fields for a report already imported, without creating a second report.
- **Name is not hidden** (user decision, 28 Nov 2026): the account holder's name is in FACTS ("Account holder's name"), and field chunks use `sanitize(raw, keep_name=True)`, which keeps name fields from the holder's own report. PAN, phone, email, address, date of birth, ID and account numbers stay removed. De-identified imports store no name, so a third party's name can never appear.
- **Monthly history merged** (28 Nov 2026): each account's `payment_history` month holds every monthly value the bureau sent: days late and asset class, balance, amount paid, high credit (CRIF), limit, past due, EMI (Experian review data). The month-by-month chunk lists them per month.
- **Missing = NA**: blank bureau values are stored as null; field chunks show every field, blanks as "NA (not reported)"; account chunks always state EMI, interest rate, last payment, tenure and last reported date, as NA when missing, so Fikarta AI says "not reported" instead of guessing.
- Import `--refresh` rebuilds the latest report in place from the file (after a mapper upgrade); no second report.

### 8.10 Language, related questions, chat memory (28 Nov 2026)
- **Reply language follows the message** (`ai_assistant.reply_language`): Devanagari → Hindi; Roman text with Hindi function words → Hinglish (answered in Roman Hinglish, credit terms in English); otherwise English. The app language setting is only a fallback for messages with no words.
- **Related questions**: the model ends each answer with `RELATED: q1 | q2 | q3` (same language); `split_related` removes it from the reply before the figure check and returns `suggestions`. Stored in `chat_messages.suggestions` (migration 8), returned by `POST /chat` and `GET /chat`; fixed replies (guard) get defaults in the user's language. The app shows them as tappable chips under the latest answer.
- **Earlier chats remembered**: every user message older than the last 5 user turns (the recent turns are already in the prompt) becomes a `past_chat` chunk ("On <date> the user wrote: ..."), scrubbed, embedded, up to 400. Only the user's own words are indexed, never Fikarta AI's replies, so old answers can never be used as facts or pass the figure check. Clearing the chat removes them on the next sync.
- **Card payments**: FACTS carry exact per-card amounts paid in the last 3 reported months and their total, so the model never adds loans to card payments.

### 8.11 Emails to lenders and Gmail (28 Nov 2026)
- **Lender directory** (`mail_store.py`, table `lender_contacts`): copied once (migration 9) from the website's RBI bank/NBFC directory (`nbfcs`: grievance and RBI-registered emails, website), several addresses per lender ordered grievance → customer care → nodal officer. Lender names from reports are matched by normalised name tokens.
- **Drafting** (`mail_assist.py`, `POST /mail/draft`): the model sees only the scrubbed problem and non-identifying account fields and writes `{NAME}`, `{PHONE}`, `{ACCOUNT}` placeholders; Fikarta fills the holder's name, phone and masked account number afterwards. `To` is the best official address; alternatives are offered.
- **Confirm to send**: `POST /mail/drafts/{id}/send` requires `confirm=true` for that one draft; with Gmail connected and `email_access` consent it is sent from the user's Gmail, otherwise a `mailto:` link opens the user's mail app. Max 10 per day. Every draft/send is audited.
- **Chat**: when the user describes a problem with a lender, the model explains the options and adds `DRAFT_FOR: <lender>`; the endpoint turns it into `action: offer_draft`, and the app shows a "Draft email to …" button, then an editable draft card with Review & send.
- **Gmail** (needs `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, redirect `https://api.fikarta.com/api/m/mail/gmail/callback`): OAuth with `gmail.readonly` + `gmail.send`, signed state, refresh token encrypted (`gmail_links`). Sync reads emails from known bank/NBFC domains (last 12 months), stores them scrubbed in `bank_emails`, and indexes them as the user's `bank_email` chunks; sent drafts are indexed as `sent_email`.
- **Bounces**: sync finds mailer-daemon replies for Fikarta-sent emails, marks the address bounced, picks the next official address, or reads the lender's own website for addresses on the lender's domain only; a new draft is created and the user is notified to confirm. Nothing is re-sent automatically.
- **Consent and erasure**: separate `email_access` consent; withdrawing it or disconnecting revokes the token and deletes Gmail data; credit-data erasure removes bank emails.

### 8.12 Model order (28 Nov 2026)
- Answers: **Claude Haiku 5.5** (`claude-haiku-5-5`, official Anthropic SDK, adaptive thinking at effort `low`, max 4000 tokens) → **Gemini** → **Groq**. `ai_assistant.provider_chain()` lists the configured providers in that order; `generate()` walks it and moves to the next model on any failure (status error, rate limit, connection error, refusal, empty text). Fails closed only when all fail.
- Small JSON steps (query rewrite, memory extraction, translation of related questions, email drafts) use the same order via `_groq_json` → `_claude_json` / `_gemini_json` / Groq.
- Claude needs alternating turns starting with the user: `_claude_turns` drops a leading assistant turn and joins consecutive same-role turns.
- Config: `ANTHROPIC_API_KEY` and `FIKARTA_AI_MODEL=claude-haiku-5-5` in the server's git-ignored `.env`.
- **Generic mailboxes only** (28 Nov 2026): `mail_store.is_personal` drops named-person addresses (firstname.lastname style); suggestions are generic customer care first, then grievance desk, then nodal officer. If a lender's directory entry has only named people, `generic_contacts` checks the lender's own website once for generic addresses on its domain; otherwise `To` stays empty for the user to fill in.
- Google OAuth keys (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, optional `GOOGLE_REDIRECT_URI`) are read from the git-ignored `.env` by `ai_assistant.load_ai_env` (the systemd unit does not load `.env` itself).
- **NOC requests go to customer care only** (28 Nov 2026): `mail_store.is_noc_request` detects NOC / no-objection / no-dues / loan-closure certificate requests (English and Hindi). For those, addresses are limited to `is_customer_care` mailboxes (care@, customer.care@, support@, service@, wecare@ ...), never grievance, nodal, compliance or named-person mailboxes; the same applies to bounce re-addressing and to the user editing the To field (rejected with a message).
- **Write-and-show** (28 Nov 2026): when the user explicitly asks Fikarta AI to write/draft/send a letter or email (English, Hinglish or Hindi), the chat reply carries `action: {type: "draft", draft}` so the editable draft card (To, Subject, text, Review & send) appears at once; otherwise an "offer_draft" button. Unsent drafts reappear when the chat reopens. The user may edit the address; for NOC requests only clearly non-care mailboxes (named person, grievance, nodal, compliance) are refused. Bounces are watched for emails sent from Gmail through Fikarta and from the phone's mail app.

### 8.13 Website and voice (28 Nov 2026)
- **fikarta.com advisor** (`fikarta-web/src/components/Studio.jsx`) uses the same pipeline as the app (`/api/m/chat`: Claude Haiku 5.5 → Gemini → Groq, guards, related questions, tables, email drafts). No sign-in wall: `POST /api/m/web/guest` creates a private web profile per browser (origin `web`, placeholder email at `guest.fikarta.invalid`, no password the user knows; rate-limited per IP); the panel shows the Terms / Privacy / AI notice next to the chat box. App users can sign in with their account from a link; their data and memory are the same.
- **Web report upload** (`POST /api/m/web/report`, `web_api.py`): Experian or CRIF JSON (full-detail mapper) or bureau PDF, saved as source `web_upload`, every field kept encrypted (identity numbers removed, holder's name kept), indexed for the AI at once. Requires the "this is my own report" confirmation (credit_report consent). Optional mobile number is saved to the profile.
- **Web summary** (`POST /api/m/web/session`) returns only first name, guest flag, AI on, report consent and report bureau/date/score.
- Web users without a report are told to upload it (never shown the app's bureau-fetch form).
- **Voice**: the website uses the browser's Web Speech API; the app uses the phone's built-in speech-to-text (`speech_to_text`, en-IN or hi-IN; Indian English also handles Hinglish), mic only on tap, question sent when the user stops speaking.
- Anthropic model is fixed to `claude-haiku-5-5` in code (`ai_assistant.ANTHROPIC_MODEL`), not configurable.
- **Web mode** (28 Nov 2026): the website sends `channel: "web"`. Then: no website articles or lender data are retrieved (answers from the user's own report only); `WEB_RULE` limits the AI to report questions, basic calculations and asking for needed details, and sends everything else (emails/NOC to banks, disputes, offers, plans, reminders, report fetch, general topics) to the Fikarta mobile app; no email drafts. Without a report, any non-calculation question gets a fixed "upload your report first" reply (no model call). `ai_assistant.calc_facts` computes EMI, total interest and total payment exactly from the user's amount, rate and tenure and puts them in FACTS.

### 8.14 Any-format PDFs, follow-up offers, security (28 Nov 2026)
- **PDF reader** (`pdf_reports.py`, used by `mobile_api._parse_pdf` and the web upload): CRIF consumer PDFs are read field by field (labelled account blocks, the year × month payment grid, summary, enquiries, score from the `PERFORM CONSUMER 300-900` line). Other layouts go through the text parser first; if that finds no score and no accounts, `ai_extract` sends only the credit sections (identity sections dropped, PII scrubbed) to the model and keeps only amounts that appear in the PDF text. Password-protected PDFs get a clear 422; scanned (image-only) PDFs are not supported (no OCR).
- **Regular payments**: open loans with no reported EMI but the same amount (≥ ₹100) paid in each of the last 3 months are listed as "likely the EMI, not confirmed by the bureau"; monthly outgo = reported EMIs + those payments, computed exactly. Grounding treats Hinglish/Hindi estimate words (lagbhag, takriban, करीब …) as estimates, so invented approximate amounts are blocked.
- **Follow-up offers**: the model may end with one `OFFER:` line (something Fikarta can do next). `mark_offer` keeps it only if it is a supported action; the reply then carries a "Yes, do it" chip (language-matched) plus up to two related questions, and an `offered` flag.
- **Tables**: a FORMAT CHECK at the end of the system prompt asks for a table whenever 2+ items with details are listed.
- **Security**: admin endpoints (`/api/v1/leads`, `/api/v1/scam-reports`, `/api/v1/pipeline/auto-publish`) need the `X-Admin-Token` header (`ADMIN_TOKEN` in the server `.env`, constant-time compare) and return 404 otherwise. Chat is limited to 20 messages per minute and 300 per day per user (429). nginx sends HSTS, nosniff, X-Frame-Options, Referrer-Policy and Permissions-Policy headers and hides its version. The app keeps tokens in secure storage, disallows backup and cleartext traffic, and release builds are obfuscated.

### 8.15 Loan advisor (28 Nov 2026)
- **Never the model**: loan requests ("I want a personal loan", "construction ke liye loan chahiye") are caught by `eligibility.detect_loan_intent` before the model in `/chat`; questions, offers, budgets and the reply text are computed in Python (`eligibility.py`, `loans_api.py`).
- **Inputs, user data only**: latest bureau report (score, open-loan EMIs, regular payments, late months, enquiries), details the user told Fikarta (versioned profile: purpose, urgency, work, income, living costs, EMIs the report doesn't show), and the latest bank statement summary.
- **Budget**: money left = income − current EMIs − living costs; the new EMI must leave a buffer (10% of income, at least ₹5,000) and stay under the lender's FOIR cap (published, else an assumed cap shown as such). Each card shows "left each month after EMI".
- **Advice**: purpose (essential vs discretionary) × budget × urgency → go ahead / borrow carefully / wait and save / improve report first, with steps (e.g. bring card usage under 30% if the user can wait).
- **Lender offers table** `server/data/lender_offers.json`: one row per lender × product with the lender's own source page and date. `scripts/verify_offers.py` opens every source page in a headless browser; a number is kept only if it appears on that page, else null ("not published"). Rows without a confirmed rate are dropped.
- **Questions**: one at a time as tap cards (`action: ask`), answered via `POST /loans/answer` or by typing; living costs can be replaced by a bank statement upload.
- **Bank statements** (`bank_statement.py`, consent `bank_statement`): text PDFs from any bank; a row counts only if its balance reconciles with the previous balance; below 90% reconciled the statement is refused. Only a summary is stored (encrypted); the PDF is not kept and nothing goes to an AI provider.
- **Web vs app**: website chats send loan requests to the app (`action: get_app`, counted redirect `/api/v1/get-app`). The app sends `X-Fikarta-Client: app/<version>`; the first app request of a website sign-up sets `users.app_converted_at`. Counts at `GET /api/v1/admin/channels` (admin token).
- **No SMS / installed-apps reading**: barred for lending apps by RBI's digital lending directions and Google Play policy; bank statements, Account Aggregator (future) and Gmail bank emails are the consented sources.
