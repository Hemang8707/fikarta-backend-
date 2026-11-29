# Content data audit

Database: `fikarta.db`

| Table | Issues |
|---|---|
| blog_articles | 18 |
| calculators | 6 |
| cities | 1 |
| glossary_terms | 2 |
| hindi_articles | 1 |
| lenders | 2 |
| loan_amounts | 4 |
| loan_apps | 4 |
| loan_kavach | 2 |
| nbfcs | 8 |
| news_articles | 3 |
| salaries | 1 |
| lenders (rates) | 9 |

## blog_articles (313 rows)
- **14** × placeholder text in `sections_json`
  - Frozen Screen UPI Scam: ₹50K Gone in 60 Seconds?: …XXX…
  - FD Rates Frozen 3 Months: …todo…
  - Lock Your Home Loan EMI for 65 Months — Worth It?: …todo…
- **3** × placeholder text in `faqs_json`
  - FD Rates Frozen 3 Months: …todo…
  - Every Market Crash Recovered: …todo…
  - RBI Gold Rumour: Is Your ₹ at Risk in 2026?: …todo…
- `summary` is `Need a loan? See what RBI-registered len` in 304 of 313 rows (copied default?)

## calculators (1672 rows)
- `default_amount` is `200000` in 1640 of 1672 rows (copied default?)
- `min_amount` is `10000` in 1646 of 1672 rows (copied default?)
- `default_tenure` is `36` in 1667 of 1672 rows (copied default?)
- `min_tenure` is `6` in 1667 of 1672 rows (copied default?)
- `max_tenure` is `60` in 1666 of 1672 rows (copied default?)
- `processing_fee` is `1.5% - 3.0%` in 1646 of 1672 rows (copied default?)

## cities (119 rows)
- `disbursal` is `Same Day` in 111 of 119 rows (copied default?)

## glossary_terms (45 rows)
- `rbi_circular` is `About this definition:Compiled from RBI ` in 42 of 45 rows (copied default?)
- `related_terms_json` is `["account-aggregator", "ai-loan-advisor"` in 41 of 45 rows (copied default?)

## hindi_articles (401 rows)
- `sources_json` is `["भारतीय रिज़र्व बैंक (RBI) डिजिटल लेंडि` in 400 of 401 rows (copied default?)

## lenders (20 rows)
- `similar_lenders_json` is `["axis-bank", "bajaj-finserv", "cashe", ` in 16 of 20 rows (copied default?)
- `show_in_salary_matrix` is `1` in 19 of 20 rows (copied default?)

## loan_amounts (213 rows)
- `kicker` is `Pre-Approved Loan Ticket • RBI 50% FOIR ` in 196 of 213 rows (copied default?)
- `min_salary` is `10000` in 213 of 213 rows (copied default?)
- `min_cibil` is `0` in 213 of 213 rows (copied default?)
- `best_tenure` is `24 to 36 Months` in 197 of 213 rows (copied default?)

## loan_apps (1376 rows)
- `min_amount` is `₹2,000` in 1227 of 1376 rows (copied default?)
- `tenure_range` is `3 to 24 Months` in 1227 of 1376 rows (copied default?)
- `cons_json` is `["Requires stable salary credit proof vi` in 1299 of 1376 rows (copied default?)
- `directory_checked_date` is `October 2026` in 1338 of 1376 rows (copied default?)

## loan_kavach (38 rows)
- `kicker` is `Borrower Legal Protection Playbook • RBI` in 32 of 38 rows (copied default?)
- `faqs_json` is `[{"q": "Can loan recovery agents legally` in 33 of 38 rows (copied default?)

## nbfcs (9093 rows)
- `fee_range` is `Up to 2.5% + GST` in 9043 of 9093 rows (copied default?)
- `max_loan` is `₹40 Lakhs` in 9093 of 9093 rows (copied default?)
- `min_cibil` is `650+` in 9093 of 9093 rows (copied default?)
- `disbursal_speed` is `Same Day` in 9043 of 9093 rows (copied default?)
- `grievance_officer` is `Principal Grievance Redressal Officer` in 8155 of 9093 rows (copied default?)
- `classification` is `Investment & Credit Company (NBFC) ( ICC` in 8704 of 9093 rows (copied default?)
- `cor_status` is `Active` in 8930 of 9093 rows (copied default?)
- `deployed_apps_json` is `[]` in 8642 of 9093 rows (copied default?)

## news_articles (730 rows)
- **1** × placeholder text in `summary`
  - Benami Property: 5 Red Flags That Risk Your Assets: …dummy…
- **1** × placeholder text in `paragraphs_json`
  - Benami Property: 5 Red Flags That Risk Your Assets: …dummy…
- `references_json` is `["Reserve Bank of India Master Direction` in 665 of 730 rows (copied default?)

## salaries (13 rows)
- `foir_percent` is `50` in 11 of 13 rows (copied default?)

## Lender rates vs verified official pages (personal loan)
- Fullerton India (now SMFG India Credit): not in the verified table (rate `12.5% – 30%` unverified)
- HDFC Bank: site says from 9.99% · lender's page says 10.25% (https://www.hdfc.bank.in/personal-loan/interest-rates-and-charges)
- Bajaj Finserv: not in the verified table (rate `10% – 30.5%` unverified)
- CASHe: not in the verified table (rate `72% p.a. (6%/mo)` unverified)
- ICICI Bank: site says from 9.99% · lender's page says 10.25% (https://www.icicibank.com/Personal-Banking/loans/personal-loan/personal-loan-interest-rates.page)
- Kotak Mahindra Bank: site says from 10.99% · lender's page says 9.99% (https://www.kotak.bank.in/en/rates/interest-rates.html)
- Muthoot Finance: not in the verified table (rate `13.5% – 32%` unverified)
- Navi: not in the verified table (rate `9% – 29.96%` unverified)
- Yes Bank: site says from 11.25% · lender's page says 10.65% (https://www.yes.bank.in/sites/web/content/published/api/v1.1/assets/CONTD0C00ACC07A042DAA4ED2E68E22B928F/native/retail_loans_interest_rates_pdf.pdf)
