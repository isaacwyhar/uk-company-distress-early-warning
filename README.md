# Distress Radar

An early-warning system for **financial distress in UK companies**, built on
free public data from [Companies House](https://www.gov.uk/government/organisations/companies-house).

> Portfolio project, built week by week: data collection (week 1), ratios and a
> rule-based early-warning score (week 2), durable storage, outcome tracking and a
> first charts notebook (week 3), a public dashboard (week 4), a Power BI report
> (week 5), company names read from the accounts themselves (week 6), the status
> of every company from Companies House's monthly snapshot (week 7), an eighth
> warning sign, a proposal to strike the company off (week 8), and a back-test of
> the accounts signs on 1,000 real insolvencies, which now sets how much each sign
> counts (stage D).

## Data sources

| Source | What we take from it |
|---|---|
| Accounts Data Product (daily ZIP of iXBRL filings) | Balance-sheet figures: total assets, current assets, creditors due within one year, net assets, cash (current and prior year); the registered company name |
| Free Company Data Product (monthly snapshot of every company on the register) | Company status, accounts and confirmation statement due dates, outstanding charges, incorporation date, first SIC code |
| Companies House REST API | Company status, accounts overdue, confirmation statement overdue (riskiest companies, daily); for the back-test, insolvency cases, filing history and past accounts |

## Project layout

```
src/distress_radar/   Python package (all project code lives here)
tests/                Automated tests (run with `pytest`)
data/raw/             Downloaded files, untouched (git-ignored)
data/processed/       DuckDB database and cleaned outputs (git-ignored)
notebooks/            Analysis notebooks with charts (see below)
.github/workflows/    Scheduled GitHub Actions jobs
```

## Setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env    # then put your API key in .env
pytest
```

## Status

- [x] Step 1 – project structure, config, DuckDB connection
- [x] Step 2 – download and parse daily accounts (iXBRL → DuckDB)

## Daily accounts ingest

```powershell
python -m distress_radar.ingest_accounts               # latest daily ZIP
python -m distress_radar.ingest_accounts --limit 200   # quick test
python -m distress_radar.ingest_accounts --date 2026-11-07
```

Result table: `accounts_balance_sheet` in `data/processed/distress.duckdb`,
one row per filed accounts document, current and prior-year columns side by side.

Extraction rules (checked against a real daily file, 2026-11-07):

| Field | iXBRL concept(s) | Notes |
|---|---|---|
| Total assets | `TotalAssets`, else `FixedAssets` + `CurrentAssets` | UK small-company balance sheets rarely tag a total |
| Current assets | `CurrentAssets` | no dimensions |
| Creditors < 1 year | `Creditors` / `CreditorsDueWithinOneYear` | dimension *WithinOneYear* or *CurrentFinancialInstruments* |
| Net assets | `NetAssetsLiabilities`, else `Equity` | no dimensions |
| Cash | `CashBankOnHand`, else `CashCashEquivalents` | micro-entity accounts usually omit cash |
| Company name | `EntityCurrentLegalOrRegisteredName` (text, `ix:nonNumeric`) | dimension-free copy preferred; tagged in 99.4% of files (week 6) |

Values apply the iXBRL `scale` (10^n) and `sign="-"` attributes.
Company numbers come from the file name first (8 characters, leading zeros restored).
Every ingest re-applies this rule to rows already stored, so rows saved by older
versions of the parser are corrected too.

## Company names (week 6)

The profile API is limited to 500 companies a day, so at first most companies had no
name. Every filing tags the registered name on its cover page, so the parser now reads
it too (`company_name` in `accounts_balance_sheet`). `v_company_risk` uses the
profile's name first (today's name, even after a change of name), else the name from
the accounts. Company **status** comes from the API or, since week 7, the monthly
snapshot (see below).

Rows saved before week 6 are filled in by:

```powershell
python -m distress_radar.backfill_names
```

It downloads each older daily ZIP again, reads only the names and fills empty rows
(never overwriting a name). A day is done once; the daily workflow runs this step
every day and it finds nothing to do afterwards. Companies House lists only about the
last week of daily ZIPs, so older days (2 and 3 Dec 2026) stay without names. First run
on main (13 Dec 2026): 88,984 names filled; 104,887 of 129,201 companies (81%) now
have a name, including every high-risk company.

## Monthly company snapshot (week 7)

The API answers one company at a time, so only the 500 riskiest companies are looked up
each day, and three of the seven warning signs (accounts overdue, confirmation statement
overdue, insolvency status) were unknown for about 95% of companies. Companies House also
publishes those facts for **every** company on the register, free:
the [Free Company Data Product](https://download.companieshouse.gov.uk/en_output.html)
(7 ZIPs, ~510 MB, 5.7 million companies). The page says it is updated monthly, but in
December 2026 a new file appeared every day (12 and 13 Dec), so the job loads whichever
is newest.

```powershell
python -m distress_radar.company_snapshot
```

- Does nothing when the newest snapshot on the page is already loaded, so the daily
  workflow runs it every day; it only downloads when a newer snapshot is listed
  (in practice daily: about 1.5 minutes on GitHub).
- Downloads the parts one at a time, keeps only the columns it needs, deletes each ZIP, then replaces
  table `company_snapshot` in one transaction (only the latest snapshot is kept).
- Maps the snapshot's status wording to the API's codes ("In Administration" →
  `administration`, "Active - Proposal to Strike off" → `active` with detail
  `active-proposal-to-strike-off`).
- One record in the 12 Dec 2026 file is split over two lines; the reader joins it back.

`v_latest_status` takes, for each company, the **more recent** of its API profile and the
snapshot (the API wins a tie). Overdue is judged on the snapshot's date; a company whose
accounts reached us after that date is not counted as overdue.

Trial on a copy of the 13 Dec 2026 database:

| | Before | After |
|---|---:|---:|
| Companies with a known status | 6,478 | 129,185 of 129,201 |
| Average warning signs checked (of 7 at the time) | 3.63 | 6.47 |
| Accounts overdue | 7 | 98 |
| Confirmation statement overdue | 162 | 2,247 |
| Insolvency status | 1 | 42 |
| High risk | 135 | 398 |
| Medium risk | 17,177 | 17,530 |

Cost: the database grows from ~44 MB to ~124 MB (backups ~58 MB compressed); loading
takes about a minute plus the download. The 16 companies without a status are no longer
on the register's live list (e.g. dissolved).

Branch trial run on GitHub (13 Dec 2026): snapshot of 13 Dec, 5,696,487 companies,
downloaded and loaded in 76 seconds; status known for 129,185 of 129,201 companies;
403 high risk. On the day this goes live the high-risk count jumps (about 135 → 400) in
the trend charts: that is new information about the same companies, not new distress.

## Company profile lookup

Needs `COMPANIES_HOUSE_API_KEY` in `.env` (free key from the
[developer hub](https://developer.company-information.service.gov.uk/)).

```powershell
python -m distress_radar.company_profile 00021205 SC702592
```

Saves to table `company_profile`: one row per company per day (re-runs on the same
day overwrite; different days build a history). Stores company status, accounts
overdue, confirmation statement overdue, next due dates and the JSON response without
its address fields: the score does not need them, and a small company's registered office
can be the owner's home. `python -m distress_radar.remove_addresses` cleans rows saved
before 23 Dec 2026 and rewrites the database file, so no copy stays in its free space; the
daily run calls it, and it does nothing once the database is clean.
Calls are spaced 0.5 s apart (API limit: 600 requests / 5 min); HTTP 429 is retried.
Known gaps: nested `_CIC.zip` filings (~0.2%) are skipped; group/charity breakdowns are ignored.
- [x] Step 3 – company profile lookup via REST API
- [x] Step 4 – daily GitHub Actions run

## Financial ratios (week 2)

Defined in [`src/distress_radar/sql/ratios.sql`](src/distress_radar/sql/ratios.sql) as DuckDB views,
refreshed after every ingest:

- `v_accounts_ratios` – one row per filing
- `v_latest_ratios` – latest filing per company

| Column | Formula |
|---|---|
| `current_ratio` (+ `_prior`) | current assets ÷ creditors < 1 year |
| `cash_ratio` | cash ÷ creditors < 1 year |
| `net_current_assets` | current assets − creditors < 1 year |
| `short_term_debt_to_assets` | creditors < 1 year ÷ total assets |
| `net_assets_change`, `net_assets_change_pct` | vs prior year (% uses \|prior\|) |
| `cash_change` | vs prior year |
| `is_net_liabilities`, `turned_net_liabilities`, `is_net_current_liabilities` | flags |

Division by zero and undisclosed figures give `NULL` (unknown), never 0.
`*_capped` columns clamp extreme values (ratios to 0–10, % change to ±1,000%) for
averages and models; `NULL` stays `NULL`.

`v_company_risk` (in [`sql/company_risk.sql`](src/distress_radar/sql/company_risk.sql)) joins the
latest ratios with each company's latest status (status, accounts / confirmation
statement overdue) from the API profile or the monthly snapshot, whichever is newer
(`status_source`). It is a LEFT JOIN: companies without a status stay, with NULLs;
`has_profile = FALSE` means not looked up in the API yet.

```powershell
python -m distress_radar.company_profile --from-db 300              # 300 riskiest: no profile, or one older than 30 days
python -m distress_radar.company_profile --from-db 300 --max-age 7  # refresh weekly instead
```

```powershell
python -m distress_radar.ratios   # (re)create views and print an overview
```

## Early-warning score (week 2)

[`sql/early_warning.sql`](src/distress_radar/sql/early_warning.sql) → view `v_early_warning`,
one row per company. Eleven rule-based flags, each TRUE / FALSE / NULL (unknown), each
worth points set from the back-test (stage D, see below):

| Flag | Source | Rule | Points |
|---|---|---|---:|
| turned net liabilities | accounts | net assets ≥ 0 last year, < 0 this year | 3 |
| net liabilities | accounts | < 0, and not just turned | 1 |
| net assets halved | accounts | still ≥ 0, but fell ≥ 50% | 2 |
| current ratio < 1 | accounts | current assets < creditors < 1 year | 0 (shown only) |
| confirmation statement overdue | profile or snapshot | API flag, or next due date before the snapshot date | 1 |
| accounts overdue | profile or snapshot | API flag, or next due date before the snapshot date | 2 |
| insolvency status | profile or snapshot | liquidation, administration, receivership, CVA, insolvency proceedings | 5 |
| proposal to strike off | profile or snapshot | Companies House proposes to remove the company from the register (week 8) | 1 |
| last accounts filed late | accounts + snapshot | latest accounts arrived over a week after their deadline (9 months after the year end; first accounts 21 months after incorporation) | 1 |
| director left | filing history | a director's appointment ended (TM01) in the 12 months before the lookup | 3 |
| new charge | filing history | a lender registered a charge (MR01) in the 12 months before the lookup | 3 |

The three net-asset flags are mutually exclusive, so one deterioration counts once.

- `risk_points` – points of the flags that are TRUE
- `red_flag_count` – flags that are TRUE, whatever their points
- `flags_known` – flags that could be checked (unknown ≠ fine)
- `flags_triggered` – readable list of the reasons
- `risk_level` – high (≥ 5 points, so any insolvency status) / medium (2–4) / low (1) / none

Until stage D every flag counted as one point (high ≥ 3 flags, medium 2, low 1). The
back-test below showed the signs are not equally strong, so they now carry points.
Step 3 rebuilt the register signs from dated filing history, confirmed their points,
and added the last three flags; with them, "high" moved from 4 to 5 points so that it
stays as selective as before. `early_warning_history` stores `risk_points` from stage D on.

### Filing-history lookup (stage D, step 3)

```powershell
python -m distress_radar.filing_history --from-db 4500   # riskiest companies due a lookup
```

The daily data has no filing history, so `director left` and `new charge` come from one
API call per company (its newest 100 filings). Only companies that already score at least
1 point are looked up, highest score first, each again after 30 days: 4,500 a day
(`FILINGS_PER_DAY`, about 50 minutes; 1,500 a day until 23 Dec 2026). That keeps at most
135,000 companies current. On 22 Dec 2026, 96,430 companies had at least 1 point (37,083
of them medium or high) and 12,000 had been looked up. The number grows with every daily
file, so companies with 1 point may wait a long time or never be reached.
For companies never looked up the two flags stay unknown. Tables `filing_event` (form
type, code and date of a few form types from the last 24 months; never names or
addresses) and `filing_history_checked` (one row per company: when it was looked up).

## Back-test: do the signs work? (stage D)

The four accounts signs were tested on 1,000 companies that went insolvent between
January 2024 and June 2026 and 2,000 similar companies that did not, using the
accounts that were public at least 3 months before each insolvency.

| Sign | Failed | Survived | Ratio |
|---|---:|---:|---:|
| Turned net liabilities | 9.3% | 3.7% | 2.5× |
| Net assets halved | 12.6% | 7.3% | 1.7× |
| Net liabilities | 24.9% | 18.3% | 1.4× |
| Current ratio below 1 | 45.8% | 37.2% | 1.2× |
| 2 or more signs | 26.9% | 16.4% | 1.6× |

- **The signs work, but modestly.** Every sign separates the two groups beyond
  chance, and still does with accounts public a year ahead.
- **The score ranks risk; it does not predict failure.** With about 1 in 200
  companies entering insolvency each year (Insolvency Service, 12 months to October
  2026), roughly 1 in 125 companies with two or more signs fails, against 1 in 300
  with none.
- **Missing accounts are a warning in their own right:** failing companies were twice
  as likely to have no recent accounts on the register.
- **Weighting the signs helps.** Judged together, turned net liabilities is the
  strongest sign and a current ratio below 1 adds almost nothing once net assets are
  known. Scored by points, medium or above catches about a third of the failures
  (against a fifth for "2 or more signs") and its flags are sharper (2.1× against 1.7×).
  Tested on held-out halves too; see [report section 8](docs/report.md#8-follow-up-weighting-the-signs-14-dec-2026).
- **The register signs are the strongest.** Rebuilt from dated filing history, an
  overdue filing or a strike-off proposal 3 months before the insolvency was 2.6 to 6.8
  times as common among the failures. Directors leaving and new charges were about 3
  times as likely, even a year ahead. With all eleven signs, medium or above flags
  about half of the failures against a fifth of the survivors; see
  [report section 9](docs/report.md#9-follow-up-the-register-signs-15-dec-2026).

The report is in [docs/report.md](docs/report.md), and the method, full tables and
limits are in [docs/backtest-design.md](docs/backtest-design.md).

```powershell
python -m distress_radar.backtest evaluate    # after candidates, sample and fetch
```

### Proposal to strike off (week 8)

When a company does not file, Companies House first sends reminders, then publishes a
notice that it proposes to strike the company off the register. The company stays
`active`, so it is not an insolvency status, but the registrar is acting: one step beyond
"overdue". The status detail `active-proposal-to-strike-off` comes from both the API and
the snapshot, so the sign is known for every company with a status.

It counts as one ordinary sign (it does not make a company high risk on its own: many
such companies are dormant shells, and the proposal is often withdrawn once they file).
It often fires together with an overdue sign, and both count on purpose: the proposal is
a stronger sign than the delay. On the 13 Dec 2026 database:

| | |
|---:|---|
| 1,114 | companies with a proposal to strike off (245 of them also overdue) |
| 403 → 592 | high risk (189 medium companies moved up) |
| 17,539 → 17,722 | medium |
| 29,670 → 29,813 | low |
| 81,589 → 81,074 | none |
| 6.47 → 7.47 | average signs checked (now of 8) |

As in week 7, the high-risk trend jumps on the day this goes live: the rule changed, not
the companies.

```powershell
python -m distress_radar.early_warning --top 20
```

## Status changes (week 3)

To test the warnings we need outcomes: did a flagged company later enter liquidation?

- `early_warning_history` (table) – each company's score, saved by the daily run on
  the days it changes. Using today's score would be circular (an insolvency status is
  itself a red flag), so we compare with the score from **before** the change.
- `v_status_changes` (view) – every change between two profile lookups of the same
  company, with `event_type`: `insolvency` (liquidation, administration, receivership,
  voluntary arrangement, or a new insolvency history), `dissolved`,
  `strike_off_proposed`, `back_to_normal` or `other`, plus `risk_level_before`.

Limits: a change is only seen when the company is looked up again (every 30 days for
the riskiest companies), so `detected_on` can be weeks after the real event
(`days_between_snapshots` shows the gap); companies never looked up show no changes.

```powershell
python -m distress_radar.status_changes            # changes by type, latest changes
python -m distress_radar.status_changes --record   # also save today's warning levels
```

## Power BI files (week 5)

`python -m distress_radar.powerbi_export` writes the data as **Parquet files** into
`powerbi/data/` (generated, so not in git), ready for Power BI Desktop
(*Get data > Parquet*). Parquet keeps the column types, so dates and money need no re-typing.

| File | One row per | Use in the report |
|---|---|---|
| `companies` | company (latest accounts, current warning level and points) | company list, KPI cards, filters |
| `risk_levels` | warning level, with sort order and rule | sorts High > Medium > Low > None |
| `warning_signs` | company x warning sign (Yes / No / Unknown) | how often each sign fires |
| `accounts` | set of accounts parsed, with ratios | distributions, accounts per file |
| `daily_levels` | day x warning level | trend over time |
| `status_changes` | status change detected | did warnings come before failures? |
| `refresh_info` | export (date range, row counts) | "data as of" card |

The daily workflow also publishes these files next to the dashboard
(`https://isaacwyhar.github.io/uk-company-distress-early-warning/data/<table>.parquet`).

**The report:** open [`powerbi/distress-radar.pbip`](powerbi/distress-radar.pbip) in Power BI
Desktop (free) and press *Refresh*: it reads the files from the website (one `DataSource`
parameter), so no Python or local files are needed. It is saved as a Power BI Project, i.e.
plain text files that git can track; Power BI's local data cache is git-ignored. The dark
theme is [`powerbi/distress-radar-dark.json`](powerbi/distress-radar-dark.json).

The report has three pages (screenshots from 17 Dec 2026, with all eleven warning signs and
the levels set by points):

**1. Overview:** key figures, companies per warning level with the rule for each level, and
high-risk companies per day.

![Power BI overview page](docs/powerbi/overview.png)

**2. Warning signs:** how much we know about each sign (Yes / No / Unknown) and how often
it fires among the companies checked. The warning-level tiles filter the page.
"Director left" and "New charge" are still mostly Unknown: filing histories are looked up
for a limited number of companies a day, riskiest first, so their rates describe riskier companies for now.

![Power BI warning signs page](docs/powerbi/warning-signs.png)

**3. Companies:** the company list, riskiest first (most points), with the signs fired, key
figures and a link to each company's Companies House page. Filter by warning level or
search by name.
The screenshot shows the High level. Points and signs differ because each sign carries its
own points: the top company has 13 points from six signs. Names come from the accounts too
(week 6), so companies not looked up yet still have a name.

![Power BI companies page](docs/powerbi/companies.png)

To build the files locally instead:

```powershell
python -m distress_radar.backup restore     # latest database into data/processed/
python -m distress_radar.powerbi_export     # writes powerbi\data\*.parquet
```

## Dashboard (week 4)

`python -m distress_radar.dashboard` builds **`site/index.html`**: one self-contained page
(no server, nothing loaded from other websites) with the key figures, companies per
early-warning level, the trend of high- and medium-risk companies over time (from
`early_warning_history`), how often each warning sign fires, the current-ratio distribution,
the 500 riskiest companies (searchable, linked to their Companies House pages) and
accounts per daily file. Every chart has hover details and a "Show as table" view, and the
page follows the reader's light/dark setting. `site/` is generated, so it is not in git.

```powershell
python -m distress_radar.dashboard          # then open site\index.html in a browser
```

**Live page:** <https://isaacwyhar.github.io/uk-company-distress-early-warning/>. The daily
workflow rebuilds it after each run on `main` and publishes it to GitHub Pages (a separate
`publish` job, the only one with Pages rights). If the page cannot be built, the day's data
is still saved and the site keeps the previous day's page.

## Charts notebook (week 3)

[`notebooks/01_first_look.ipynb`](notebooks/01_first_look.ipynb) charts what the pipeline
has collected: companies per early-warning level, which warning signs fire most often,
the spread of the current ratio, and accounts per daily file. GitHub shows it with its
charts; to re-run it on fresh data:

```powershell
pip install -r requirements-notebooks.txt   # once: JupyterLab, matplotlib, pandas
python -m distress_radar.backup restore     # latest database into data/processed/
jupyter lab notebooks/01_first_look.ipynb   # then Run > Run All Cells
```

The notebook copies the database into memory read-only, so it never changes the file and
never blocks the daily ingest.

## Looking inside the database

```powershell
python -m distress_radar.peek                    # list all tables and views
python -m distress_radar.peek v_early_warning --limit 5 --columns company_number,flags_triggered
```

## Automation (GitHub Actions)

[`.github/workflows/daily-accounts.yml`](.github/workflows/daily-accounts.yml) runs every day
at 10:00 UTC (and on demand via **Actions → Daily accounts ingest → Run workflow**):

1. install dependencies and run the test suite (stops on failure)
2. restore the DuckDB database from the previous run (Actions cache; if it is gone,
   the newest `db-backup` Release copy)
3. download and parse the latest daily accounts ZIP, then fill in company names for
   older days that still lack them (see *Company names*; never fails the run), and load
   the monthly company snapshot when a new one is out (see *Monthly company snapshot*;
   never fails the run)
4. look up the profiles of the 500 riskiest companies whose profile is missing or older
   than 30 days (`PROFILES_PER_DAY`, ~5 minutes). If the API fails, the step is marked
   failed but the day's accounts are still saved; a single failing company is skipped
   and retried the next day. Then look up the filing histories of up to 4,500 companies
   with at least 1 point (`FILINGS_PER_DAY`, ~50 minutes), under the same rules
5. save today's warning levels to `early_warning_history` (companies whose score changed)
6. save the database to the cache and (on main) to the `db-backup` Release, upload it as
   an artifact (kept 14 days), write a run summary (rows, files loaded, profiles looked
   up, companies per risk level, status changes detected)
7. (on main) keep the schedule switched on - see below

One-time setup: add the repository secret `COMPANIES_HOUSE_API_KEY`
(**Settings → Secrets and variables → Actions → New repository secret**).

### Durable storage (week 3)

The Actions cache is fast but GitHub deletes entries unused for 7 days, so every
run on `main` also uploads a compressed, dated copy of the database
(`distress-YYYY-MM-DD.duckdb.gz`) to the GitHub Release **`db-backup`**, keeping the
newest 7. When a run finds no cache, it restores the newest copy from there.
An empty database is never uploaded, and old copies are deleted only after the new
one is uploaded.

```powershell
python -m distress_radar.backup list      # needs the GitHub CLI (gh), logged in
python -m distress_radar.backup restore   # download the newest copy to data/processed/
```

### Keeping the schedule alive (week 3)

GitHub switches off scheduled workflows in public repositories after 60 days without
a commit, which would silently stop the daily collection. Each run on `main` therefore
calls the GitHub API to "enable" the workflow again (`actions: write` permission),
which resets that 60-day clock without dummy commits. If this step ever fails, the
data run still succeeds; GitHub also emails the owner a warning before disabling.
