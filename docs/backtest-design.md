# Back-test design (stage D, draft for review)

Status: **full run done (section 10).** Written 13 Dec 2026. The signs were then
weighted by this evidence (14 Dec 2026): see [report.md, section 8](report.md#8-follow-up-weighting-the-signs-14-dec-2026).

## 1. The question

Do the four warning signs that come from the accounts actually appear **before**
companies fail, and more often than in companies that do not fail?

The four accounts signs (same rules as `sql/early_warning.sql`):

| Sign | Rule |
|---|---|
| Turned net liabilities | net assets went from positive last year to negative this year |
| Net liabilities | net assets below zero (and not just turned) |
| Net assets halved | still positive, but fell by 50% or more |
| Current ratio below 1 | current assets / creditors due within one year < 1 |

The other four signs (two overdue filings, insolvency status, proposal to strike
off) describe the company **today** and cannot be rebuilt for the past from the
accounts alone. Rebuilding the "accounts overdue" sign from filing dates is an
optional second phase (section 9).

## 2. Why not the bulk archive

Companies House's historic monthly accounts archive
(`historicmonthlyaccountsdata.html`) showed "Service Unavailable" on 13 Dec 2026,
and every `Accounts_Monthly_Data-*.zip` returned 404. An internet-archive copy from
August 2026 still listed files from 2008 to December 2025 (about 2 GB per month), so
this looks recent. If the archive comes back, it could replace step 5 below. The
rest of the design stays the same.

## 3. Design: compare failed companies with similar survivors

This is a **case-control** design.

- **Cases:** companies that entered insolvency between **1 Jan 2024 and 30 Jun 2026**.
- **Controls:** companies that are still active today, two for every case.

For each company we take the last accounts that were **public at least 3 months
before** a reference date, then apply the four signs.

- For a case, the reference date is the start of its insolvency.
- For a control, it is a date drawn at random from the cases' dates. Both groups
  then cover the same calendar period.

So the question becomes: *"Looking only at what was public 3 months before the
failure, would the sign have been on?"*

### Which insolvencies count

| Case type (from the API) | Use? | Why |
|---|---|---|
| `creditors-voluntary-liquidation` | yes | insolvent: the creditors are not paid in full |
| `compulsory-liquidation` | yes | wound up by the court, usually on a creditor's petition |
| `in-administration` (and related administration types) | yes | insolvent rescue or sale |
| `members-voluntary-liquidation` | **no** | **solvent** liquidation: all debts are paid (e.g. owner retiring) |
| `receiver-manager`, `administrative-receiver` | no | mostly legacy or property-specific |
| `corporate-voluntary-arrangement` | no | a deal with creditors; the company may carry on |

The reference date is the earliest date in the case (e.g. `wound-up-on`,
`commencement-of-winding-up`, `administration-started-on`).

### Making the two groups comparable

Young companies fail more often. They also show net liabilities more often, because
start-up losses are common. If the controls were older on average, the signs would
look better than they are. So controls are **frequency-matched on incorporation
year**: each incorporation year gets twice as many controls as it has cases.

## 4. Building the candidate lists (tested on 13 Dec 2026)

The API's `advanced-search/companies` endpoint filters by `company_status` and
incorporation date. It returns up to 5,000 rows per call, but cannot read past
about the 10,000th row (`start_index` 20,000 gave HTTP 500). So the list is pulled
in incorporation-date slices of fewer than 10,000 companies each.

Hits on 13 Dec 2026:

| Incorporated | liquidation | administration |
|---|---:|---:|
| up to 2009 | 44,850 | 1,492 |
| 2010–2014 | 17,113 | 586 |
| 2015–2017 | 15,709 | 510 |
| 2018–2019 | 13,927 | 367 |
| 2020–2021 | 8,121 | 356 |
| 2022–2024 | 7,645 | 491 |

The status list includes old cases that have been open for decades. In a random
30 from the first 10,000 rows, about a quarter started in 2023–2024, and 3 were
members' voluntary liquidations. So candidates are sampled at random from the
full list. Each is checked with `/company/{number}/insolvency` for the case type
and start date, and only those that pass section 3 are kept.

Companies that went into liquidation in 2024 and were already **dissolved** by
now are missed, because they no longer have the liquidation status. A random 30
companies dissolved in 2025–2026 had no insolvency case at all: most dissolutions
are voluntary strike-offs. Searching them would cost many calls for few cases. This
is a known bias (section 8).

Controls come from the same search with `company_status=active` and
`company_type=ltd`, using the same incorporation slices.

## 5. Getting the old accounts (tested on 13 Dec 2026)

For each sampled company:

1. `GET /company/{number}/filing-history?category=accounts` returns each filing
   with its date, `made_up_date`, accounts type and a `document_metadata` link.
2. Choose the filing (rule below).
3. `GET` its document metadata. Electronically filed accounts list
   `application/xhtml+xml` (iXBRL) as well as `application/pdf`.
4. `GET links.document` with `Accept: application/xhtml+xml`. The API answers with
   a redirect to the file. The file is the same iXBRL format the daily ingest
   already parses, so `ixbrl_parser.parse_ixbrl()` is reused unchanged. It also
   reads last year's comparative figures from the same file, so "turned net
   liabilities" and "net assets halved" work from one filing.

**Choosing the filing:** take the latest accounts filing with

- filing date at least 3 months before the reference date (main analysis), and
- balance sheet date no more than 30 months before the reference date.

If there are none, the company is recorded as **"no recent accounts"**. Failing
companies often stop filing, so this is a result, not just missing data.

Filings without iXBRL (paper or PDF only) are counted and skipped. Dormant-company
accounts are counted and excluded from both groups, because the signs mean nothing
for a company with no trade.

## 6. Size, speed and rate limit

Target: **about 1,000 cases and 2,000 controls.** The yield of in-window cases is
not known yet, so a pilot comes first (section 10).

| Step | API calls (approx.) |
|---|---:|
| candidate lists (search, 5,000 per call) | 60 |
| insolvency check of about 3,000 liquidation/administration candidates | 3,000 |
| filing history, 3,000 companies | 3,000 |
| document metadata + file, 3,000 companies | 6,000 |
| **total** | **about 12,000** |

The API allows 600 calls per 5 minutes per key. The back-test will throttle itself
to **1 call per second** (half the limit) and back off on HTTP 429. At that speed the
run takes about 3½ hours.

- It runs **locally, once**, not in GitHub Actions.
- It avoids 09:30–11:00 UTC, so the daily workflow (10:00 UTC, about 500 profile
  calls) keeps its share of the limit.
- Every response is saved as it arrives, so the run can stop and resume without
  repeating calls.

## 7. Outputs

The evaluation reports:

- **Per sign:** the share of cases flagged and the share of controls flagged.
  - Share of cases flagged = **sensitivity**: how many failures the sign caught.
  - Share of controls flagged = **false-alarm rate**.
  - Their ratio = **lift**.
  - Every share has a 95% Wilson confidence interval.
- **Number of accounts signs on (0 / 1 / 2+):** the same two shares for each count.
  - 2 or more signs is the rule behind today's "medium" level.
- **Lead time:** the same table using only accounts filed at least 12 months before
  the failure. This shows whether the signs give a real early warning or only appear
  at the last minute.
- **Coverage:** companies sampled, with iXBRL, dormant, and "no recent accounts",
  for each group.
- **"Out of 100 flagged companies, how many fail?"** A case-control sample cannot
  answer this directly, because we chose the 1 : 2 mix ourselves. It needs the real
  yearly company insolvency rate from the Insolvency Service statistics. That rate
  must be checked at the source before use.

Results are aggregated only. Company-level data stays in the local database.

## 8. Known limits and biases

- **Dissolved liquidations are missed** (section 4). Cases are companies still in
  liquidation or administration today. Quick liquidations that already ended are
  under-represented.
- **Controls are survivors by definition.** That is correct for the question asked,
  but the shares are not population rates (see section 7).
- **Small accounts often lack detail.** Micro-entity and abridged accounts may not
  split current assets and creditors, so some signs are unknown, as they are today.
  Unknown is reported, never counted as "no".
- **Missing years before an insolvency.** The last accounts before an insolvency are
  often old or missing. Sections 5 and 7 report this instead of hiding it.
- **No tuning on the same data.** If thresholds are changed after the back-test, the
  sample is split in half first: one half to tune, the other to confirm. Otherwise
  the result would flatter the rules.

## 9. Optional phase 2: the overdue sign in the past

Filing history gives every accounts filing date and balance sheet date. From these
we can estimate whether accounts were **overdue at the reference date**: private
companies must file within 9 months of the balance sheet date. Extensions and
first-year rules make this an estimate, so it is kept separate from the main
results.

## 10. Build plan

1. **Pilot:** 50 cases and 100 controls, end to end. Measure the case yield, the
   iXBRL share and the time per company. Adjust the sample size.
2. **Module** `src/distress_radar/backtest.py`, with steps `candidates`, `sample`,
   `fetch` (resumable) and `evaluate`.
   - It uses its own database, `data/processed/backtest.duckdb` (git-ignored), so
     the daily database is untouched.
   - The four signs are computed with the **same expressions** as
     `early_warning.sql`. A test checks that both give the same answer on fixture
     data.
3. **Tests:** filing choice (3-month and 30-month rules), case-type filter (members'
   voluntary liquidation excluded), "no recent accounts", 429 back-off and resume.
4. **Full run** (about 3½ hours, locally).
5. **Notebook and README section** with the tables from section 7. These feed the
   written report (stage D).

### Pilot result (13 Dec 2026)

The pilot used 50 cases and 100 controls, and the module is
`src/distress_radar/backtest.py`.

**Cost**

| Step | API calls | Time |
|---|---:|---|
| Candidate lists | 64 | about 9 minutes (each call returns 5,000 rows) |
| Sampling | about 200 | |
| Fetching | 375 | |

- **Candidate lists:** 105,995 companies in liquidation and 3,718 in administration.
- **Sampling:** 135 random candidates were checked to find the 50 cases, a yield of
  about 40%.
- **Fetching:** about 2.5 calls per company.

**Matching and data quality**

- Cases and controls have the same median age, 8 years.
- The cases were 37 creditors' voluntary liquidations and 13 compulsory
  liquidations, with no administrations.
- All 181 parsed accounts had a balance sheet date equal to the filing's made-up
  date.

**Accounts public at least 3 months before the insolvency** (shares of companies
whose accounts could be checked):

| Sign | Cases | Controls |
|---|---:|---:|
| Turned net liabilities | 9% (4/43) | 3% (2/71) |
| Net liabilities | 23% (10/43) | 18% (13/73) |
| Net assets halved | 28% (11/40) | 4% (3/71) |
| Current ratio below 1 | 67% (24/36) | 33% (19/58) |
| 2 or more signs | 37% (16/43) | 15% (11/73) |
| No sign | 23% (10/43) | 64% (47/73) |

At a 12-month lead time, 36% of the cases had no accounts public in time, and the
two groups were much closer. With 27 cases, the confidence intervals are too wide
to read anything into that yet.

"Net liabilities" on its own barely separates the groups: about 1 in 6 small
companies carry net liabilities for years. The movement signs and the current ratio
separate them much better.

These were pilot numbers with wide intervals. The full run below replaces them.

### Full result (13 Dec 2026)

The full run used 1,000 cases and 2,000 controls.

**Cost:** about 14,300 API calls in about 4 hours (17:41 to 21:41 UTC).

| Step | API calls |
|---|---:|
| Sampling (2,523 candidates checked, a yield of 40%) | 4,955 |
| Fetching (about 3.1 calls per company) | about 9,300 |

- **No rate limiting:** the API never answered "too many requests" at one call per
  second.
- **One dropped connection:** the file server dropped the connection once, at
  company 2,750. The download now retries in that case (it asks Companies House
  for a fresh link first), and the run resumed where it stopped.

**Matching and data quality**

- **Cases:** 711 creditors' voluntary liquidations, 224 compulsory liquidations and
  65 administrations.
- **Insolvency dates:** 299 in 2024, 411 in 2025 and 290 in the first half of 2026.
- **Age and matching:** cases and controls have the same median age, 9 years.
  Every case has exactly 2 controls, and no company is in both groups.
- **Balance sheet dates:** 3,205 of the 3,206 parsed accounts have a balance sheet
  date equal to the filing's made-up date.

**Accounts public at least 3 months before the insolvency** (95% intervals in
brackets; shares of companies whose accounts could be checked):

| Sign | Cases | Controls | Ratio |
|---|---:|---:|---:|
| Turned net liabilities | 9.3% (7.4–11.6), 68/734 | 3.7% (2.9–4.9), 53/1,418 | 2.5× |
| Net assets halved | 12.6% (10.4–15.2), 90/715 | 7.3% (6.1–8.8), 100/1,365 | 1.7× |
| Net liabilities | 24.9% (21.9–28.1), 187/752 | 18.3% (16.4–20.4), 264/1,444 | 1.4× |
| Current ratio below 1 | 45.8% (42.1–49.6), 307/670 | 37.2% (34.5–40.1), 428/1,149 | 1.2× |
| 2 or more signs | 26.9% (23.8–30.1), 202/752 | 16.4% (14.6–18.4), 237/1,446 | 1.6× |
| No sign | 40.2% (36.7–43.7), 302/752 | 58.0% (55.4–60.5), 838/1,446 | 0.7× |

**What could be checked** (3-month lead):

| Outcome | Cases | Controls |
|---|---:|---:|
| Accounts parsed | 75.2% | 72.3% |
| No accounts public in time (none in the 30 months before) | 17.4% | 8.5% |
| Dormant accounts | 2.1% | 12.2% |
| Paper or PDF only, or no figures found | 5.3% | 6.9% |

**Accounts public at least 12 months before:** the picture is the same, only with
fewer companies to check (55% of cases and 56% of controls parsed).

- 2 or more signs: 24.1% of cases against 16.0% of controls.
- Turned net liabilities: 8.2% against 3.5%.
- No accounts public in time: 38.2% of cases against 26.6% of controls.

**What this means**

1. **The pilot overstated the signs.** For example, net assets halved was 28%
   against 4% in the pilot and 12.6% against 7.3% in the full run. Fifty cases were
   too few to judge.
2. **Every sign separates the groups, and the intervals do not overlap.** But the
   gaps are modest. Most failing companies (about 73%) show at most one sign, and
   about 1 in 6 healthy companies shows two or more. The signs rank companies by
   risk; they do not pick out the ones that will fail.
3. **"Turned net liabilities" is the strongest single sign** (2.5×). It is also
   rare, so it catches few cases.
4. **The signs still work 12 months ahead.** The pilot's opposite result at
   12 months was noise from 27 cases.
5. **Missing accounts are a warning sign in their own right.** Failing companies
   were twice as likely to have no recent accounts on file (17.4% against 8.5%).
   That supports the overdue-accounts sign and phase 2 (section 9).
6. **Dormant accounts point the other way.** 12% of controls file dormant accounts
   against 2% of cases: a dormant company has little to go wrong.

These are case-control ratios, not the chance that a flagged company fails. That
chance also depends on how rare insolvency is (the base rate), which has to be taken
from Insolvency Service statistics, checked at the source.

## 11. Privacy

Insolvency cases list the practitioners' names, and filings can name directors.
None of this is stored. The back-test keeps only:

- company numbers
- case types and dates
- filing dates and accounts figures

## 12. Decisions for the owner

| # | Decision | Proposed default |
|---|---|---|
| 1 | Insolvency window | 1 Jan 2024 to 30 Jun 2026 |
| 2 | Lead time | 3 months (main), 12 months (check) |
| 3 | Size | about 1,000 cases, 2,000 controls (after the pilot) |
| 4 | Case types | creditors' voluntary liquidation, compulsory liquidation, administration |
| 5 | Phase 2 (overdue sign) | later, after the main results |
