# Do the warning signs work? A back-test of Distress Radar

*Written 13 Dec 2026. The method and full tables are in
[backtest-design.md](backtest-design.md); this report is the short version for
readers.*

## Summary

Distress Radar flags UK companies whose public accounts show signs of financial
strain. To test the four accounts signs, I took 1,000 companies that went insolvent
between January 2024 and June 2026 and 2,000 similar companies that did not. I
then read the accounts each company had on the public register **before** it
failed.

- **The signs work, but modestly.** Every sign was more common in the companies
  that went on to fail, and the difference is well beyond chance. The strongest,
  a company whose net assets turned negative, was 2.5 times as common among the
  failures.
- **They rank companies by risk; they cannot pick out the ones that will fail.**
  About 1 in 6 healthy companies shows two or more signs, and most failing
  companies (73%) show one sign or none.
- **Not filing is itself a warning.** Failing companies were twice as likely to have
  no recent accounts on the register (17% against 9%).
- **In real terms:** about 1 in 200 companies enters insolvency each year. Among
  companies with two or more signs, roughly 1 in 125 does; among companies with
  none, roughly 1 in 300.
- **Follow-up:** the score now gives each sign points by its strength (section 8).
  That catches about a third of the failures at medium or above, against a fifth
  before, with sharper flags.

## 1. The question

When this back-test was run, the daily score combined eight signs (it now has eleven,
see section 9). Four come from the latest accounts:

| Sign | Rule |
|---|---|
| Turned net liabilities | net assets were zero or more last year, below zero this year |
| Net liabilities | net assets below zero, and not just turned |
| Net assets halved | net assets still zero or more, but down by half or more |
| Current ratio below 1 | current assets less than creditors due within one year |

The other four (accounts overdue, confirmation statement overdue, a proposal to
strike off and an insolvency status) come from the company's register entry today.
They cannot be checked in the past the same way, so this back-test covers the four
accounts signs only.

The question is simple: **did companies that failed show these signs in accounts
that were already public before they failed, more often than companies that did
not fail?**

## 2. How it was tested

The test compares failed companies with similar survivors. Medical research calls
this a case-control study. An auditor would recognise the logic of an analytical
review: compare the population you are worried about with a comparable one, and see
which indicators actually differ.

- **Cases:** 1,000 private limited companies, chosen at random, that entered a
  creditors' voluntary liquidation (711), a compulsory liquidation (224) or an
  administration (65) between January 2024 and June 2026. Solvent liquidations were
  left out: a company that pays all its debts did not fail.
- **Controls:** for each case, 2 active companies incorporated in the same year,
  also chosen at random. Each control is judged at its case's insolvency date.
- **The accounts used:** the latest accounts that were public at least 3 months
  before the insolvency date, with a balance sheet date no more than 30 months
  earlier. A second run required 12 months instead of 3.
- **The signs:** worked out with exactly the same SQL as the daily pipeline, so the
  test measures the live system, not a copy of it.

All data came from the Companies House API: the insolvency cases, the filing
history and the original iXBRL accounts. The full run took about 14,300 API calls
over 4 hours.

## 3. Results

**Accounts public at least 3 months before the insolvency.** Shares are of the
companies whose accounts could be checked, with 95% confidence intervals:

| Sign | Failed | Survived | Ratio |
|---|---:|---:|---:|
| Turned net liabilities | 9.3% (7.4–11.6) | 3.7% (2.9–4.9) | 2.5× |
| Net assets halved | 12.6% (10.4–15.2) | 7.3% (6.1–8.8) | 1.7× |
| Net liabilities | 24.9% (21.9–28.1) | 18.3% (16.4–20.4) | 1.4× |
| Current ratio below 1 | 45.8% (42.1–49.6) | 37.2% (34.5–40.1) | 1.2× |
| 2 or more signs | 26.9% (23.8–30.1) | 16.4% (14.6–18.4) | 1.6× |
| 1 sign | 33.0% (29.7–36.4) | 25.7% (23.5–28.0) | 1.3× |
| No sign | 40.2% (36.7–43.7) | 58.0% (55.4–60.5) | 0.7× |

For every sign, the two intervals do not overlap: the differences are not chance.

**Accounts public at least 12 months before.** The pattern holds a year ahead:

- 2 or more signs: 24.1% of the failed companies against 16.0% of survivors.
- Turned net liabilities: 8.2% against 3.5%.

**Companies whose accounts could not be checked** (3-month lead):

| | Failed | Survived |
|---|---:|---:|
| Accounts read | 75% | 72% |
| No accounts public in time | 17.4% | 8.5% |
| Dormant accounts | 2.1% | 12.2% |
| Paper or PDF only, or no figures found | 5.3% | 6.9% |

## 4. What the ratios mean in practice

A ratio of 2.5× does not mean a flagged company has a 2.5% or 25% chance of
failing. That depends on how rare insolvency is in the first place.

The Insolvency Service puts the company insolvency rate in England and Wales at
**49.0 per 10,000 companies** in the 12 months to October 2026 (about 1 in 204),
down from 53.4 a year earlier. ([Company insolvencies, October 2026](https://www.gov.uk/government/statistics/company-insolvencies-october-2026),
accredited official statistics, published 17 Nov 2026.)

Combining that rate with the ratios above gives a rough yearly chance of insolvency
for each group:

| Group | Chance of insolvency | About 1 in |
|---|---:|---:|
| All companies | 0.49% | 204 |
| Turned net liabilities | 1.2% | 83 |
| No recent accounts on the register | 1.0% | 100 |
| 2 or more signs | 0.8% | 125 |
| 1 sign | 0.6% | 159 |
| No sign | 0.3% | 294 |

Put another way, take 10,000 companies with readable accounts. About 49 will fail
within a year. The "2 or more signs" filter flags about 1,640 companies. Only
about 13 of the flagged companies will fail, and about 36 of the failures will not
be flagged.

These figures are approximate. The official rate counts every company on the
effective register, while the back-test covers private limited companies, judged
on their latest accounts. The conversion also assumes the controls are typical of
companies that do not fail. Treat the table as an order of magnitude, not a
forecast.

## 5. What this means for Distress Radar

1. **Treat the score as a risk ranking, not a prediction.** This is how an auditor
   uses analytical review: to decide where to look first, not to reach a
   conclusion. A "high risk" company still most likely survives the year.
2. **The signs are not equally strong.** Turned net liabilities (2.5×) is worth
   about twice as much as a current ratio below 1 (1.2×), yet the score counted each
   as one point. The score now weights them by this evidence (section 8).
3. **Missing accounts deserve weight.** A company with no recent accounts on the
   register was twice as likely to fail. The live score already has an "accounts
   overdue" sign, and this result supports it. It has not been back-tested
   directly yet (see the design doc, section 9).
4. **Dormant companies are lower risk.** They have little trade to go wrong, and
   their accounts usually carry none of the figures the signs use, so they rarely
   get an accounts sign.
5. **The register signs are probably stronger.** A proposal to strike off or an
   overdue filing is a later, sharper signal than year-old accounts. Testing them
   needs dated filing-history events, the obvious next data source.

## 6. Limits

- **Only 75% of failing companies could be checked.** The rest had no recent
  accounts, dormant accounts, or paper-only filings. Results describe companies
  with readable accounts.
- **Small-company accounts are thin.** Most UK companies file filleted balance
  sheets with no profit and loss account. The signs can only use the balance sheet.
- **Matching is on incorporation year only.** Industry and size were not matched;
  the snapshot's SIC codes could add industry matching later.
- **One period.** 2024 to mid-2026 had historically high insolvency numbers. The
  ratios may differ in another economic climate.
- **The 3-month lead is a minimum.** Many of the accounts used were public for well
  over a year before the insolvency, so the warning time varies.
- **No personal data.** Insolvency practitioners' and directors' names were never
  stored; only company numbers, case types, dates and accounts figures were kept.

## 7. Reproducing it

```powershell
python -m distress_radar.backtest candidates          # lists of insolvent companies (~9 min)
python -m distress_radar.backtest sample --cases 1000 # cases and matched controls (~1.5 h)
python -m distress_radar.backtest fetch               # filing histories and accounts (~2.5 h)
python -m distress_radar.backtest evaluate            # the tables in this report
```

Every step can be stopped and resumed. The sample is random, so a new run gives
slightly different numbers. The seed (2026) is fixed to keep runs repeatable on
the same candidate lists.

## 8. Follow-up: weighting the signs (14 Dec 2026)

Point 2 of section 5 said the signs are not equally strong. The live score now
gives each sign **points** based on this back-test, instead of one point each.

**How the points were set.** One model (a logistic regression) looked at all
3,000 companies at once, with the accounts that were public 3 months before the
reference date. Looking at the signs together matters: a company with net
liabilities usually also has a current ratio below 1, so counting both double
counts one problem. The model gives each sign's own effect on the odds of failing,
with the others held equal. One point is about 1.5 times higher odds:

| Sign | Odds, others held equal (95% range) | Points |
|---|---:|---:|
| Turned net liabilities | 3.2× (2.1–4.7) | 3 |
| Net assets halved | 2.1× (1.6–2.9) | 2 |
| No recent accounts (→ "accounts overdue") | 2.4× (1.9–3.1) | 2 |
| Net liabilities | 1.7× (1.3–2.2) | 1 |
| Current ratio below 1 | 1.1× (0.9–1.4) | 0 |

- **Current ratio below 1 now scores nothing.** On its own it looked useful (1.2×),
  but almost all of that came from the net-asset signs it travels with. Once net
  assets are known it adds nothing clear. It is still shown, as context.
- **Accounts overdue gets 2 points.** The back-test could not see the overdue flag
  itself (it needs past company records), so "no recent accounts on the register"
  stands in for it. That is close to "accounts overdue by some months".
- **Three signs keep their old weight** because they were not tested: confirmation
  statement overdue (1), proposal to strike off (1), and an insolvency status, which
  is the event itself (4, enough for "high" on its own).
- **Levels:** high 4 points or more, medium 2–3, low 1, none 0. One strong sign is
  now enough for medium.
- **Dormant accounts** made failure about 5 times less likely (0.2×). They do not
  get points; they rarely fire any sign anyway.

**Is it better?** Both rules on the same 3,000 companies (no recent accounts
counted as "accounts overdue" for both):

| Rule | Failed companies flagged | Survivors flagged | Ratio |
|---|---:|---:|---:|
| Old: 2 or more signs (medium+) | 20.2% | 11.8% | 1.7× |
| New: 2 or more points (medium+) | 33.2% | 16.1% | 2.1× |

The new rule catches more of the failures **and** its flags are more telling. With
the base rate from section 4, about 1 in 100 companies at medium or above fails in
a year (about 1 in 120 under the old rule). Out of 10,000 companies, the new rule
flags about 1,600 and catches about 16 of the 49 failures; the old one flagged
about 1,200 and caught about 10.

**Checking it fairly.** These numbers come from the same companies the points were
set on, which flatters them. So the points were also set on a random half of the
matched groups and tested on the other half, 20 times over. On the unseen half the
new rule caught about 41% of failures at 1.9×, against about 20% at 1.7× for the
old one. The points barely moved between halves: turned net liabilities came out
at 3 in 15 of the 20 runs, net assets halved at 2 in 18.

**What changes on the live data** (114,146 companies, 13 Dec 2026 database):

| Old level → new level | Companies | Why |
|---|---:|---|
| low → none | 13,409 | current ratio below 1 only |
| medium → low | 10,556 | net liabilities + current ratio below 1 |
| low → medium | 6,178 | one strong sign: turned, halved, or accounts overdue |
| Medium or high, in total | 15,238 → 10,860 | 13.3% → 9.5% of companies |

The daily history keeps the old levels for earlier days, so the trend lines step
once, on the day the rule changed. Re-run `python -m distress_radar.backtest
evaluate` to see both rules side by side ("signs on: 2+" and "points: 2+").

## 9. Follow-up: the register signs (15 Dec 2026)

Three live signs come from the company register, not the accounts: accounts overdue,
confirmation statement overdue and a proposal to strike off. Companies House keeps no
record of their past state, so the first back-test could not test them. But every
filing has a date, so the register as it stood on any past day can be rebuilt from the
filings made by then, like an auditor's cut-off test. The full filing history of the
same 3,000 companies was read (3,172 API calls), keeping only form types and dates.

**Three months before the insolvency:**

| Sign | Failed | Survived | Own effect, other signs held equal |
|---|---:|---:|---:|
| Accounts overdue | 28.1% | 9.2% | 2.5× |
| Confirmation statement overdue | 19.6% | 7.4% | 1.3× |
| Proposal to strike off | 9.4% | 1.4% | 3.2× |
| Last accounts filed late *(new)* | 36.7% | 17.6% | 2.1× |
| Director left in the last year *(new)* | 16.0% | 6.2% | 3.5× |
| New charge in the last year *(new)* | 4.7% | 1.9% | 2.9× |

*Own effects from one model with these signs and the accounts signs together.*

- **The register signs are the strongest so far**, and the live points fit them. An
  overdue confirmation statement adds little once overdue accounts are known.
- **Directors leaving and new charges** are strong and independent of the rest, and
  still about 3× a year ahead. A lender taking security, or a director stepping down,
  often comes before the end.
- **Caution:** the survivors were picked among companies still active today. A
  company that got a strike-off notice and was then dissolved could never be picked,
  so the register-sign ratios are upper bounds, the strike-off one most of all.

**What changed in the live score:**

| Sign | Points |
|---|---:|
| Last accounts filed late | 1 |
| Director left (last 12 months) | 3 |
| New charge (last 12 months) | 3 |
| Insolvency status | 5 (was 4, still enough for "high" alone) |

High now starts at **5 points** (medium 2–4). Late filing gets 1 point, not the 2 the
model suggests: at 2 points it would put on its own 1 in 6 healthy companies at
medium. Late filing is read from data the pipeline already has. Directors and charges
need the filing history, which is looked up each day for up to 4,500 companies (1,500
until 23 Dec 2026) that already score at least 1 point, each again after 30 days; for the others those two signs stay
unknown.

**Effect in the back-test** (that lookup limit included):

| Rule | Medium+: failed | Medium+: survived | High: failed | High: survived |
|---|---:|---:|---:|---:|
| Before step 3 (8 signs, high 4+) | 42.9% | 17.1% | 9.1% | 1.3% |
| Now (11 signs, high 5+) | 53.3% | 20.9% | 12.4% | 1.6% |

Medium or above now flags about half of the failures at the same hit rate (2.5×), and
"high" catches more failures while staying as precise (about 7.8×). The method, tables
and data needs are in [backtest-design.md, section 13](backtest-design.md#13-step-3-the-register-signs-rebuilt-from-filing-history).
