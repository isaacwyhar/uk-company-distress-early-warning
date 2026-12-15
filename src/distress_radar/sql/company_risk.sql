-- Combine the data sources into one row per company:
--   * financial ratios from the filed accounts   (v_latest_ratios)
--   * status and filing deadlines from the API profile (company_profile)
--     or the monthly snapshot (company_snapshot), whichever is newer
-- Runs after ratios.sql, because it builds on v_latest_ratios.


-- The profile table keeps one snapshot per company per day (history).
-- For the combined view we only want each company's most recent snapshot.
-- Same technique as v_latest_ratios: number the rows newest-first, keep #1.
CREATE OR REPLACE VIEW v_latest_profile AS
SELECT *
FROM company_profile
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY company_number
    ORDER BY snapshot_date DESC, fetched_at DESC
) = 1;


-- Status and filing deadlines can come from two places (week 7):
--   * the API profile        (company_profile, ~500 companies a day)
--   * the monthly snapshot   (company_snapshot, every company on the register)
-- For each company we use the MORE RECENT of the two; on the same date the
-- API wins (it is the more detailed source). Like taking the latest
-- confirmation for each balance: a bank letter from yesterday beats last
-- month's statement, and last month's statement beats nothing at all.
--
-- "Overdue" in the snapshot is judged on the snapshot's own date, just as
-- the API judges it on the day it is asked.
-- Only companies we have accounts for are kept, so the 5.7 million snapshot
-- rows are filtered down first (much faster for every query after).
CREATE OR REPLACE VIEW v_latest_status AS
SELECT *
FROM (
    SELECT
        company_number,
        snapshot_date                     AS status_date,
        'api'                             AS status_source,
        company_status,
        company_status_detail,
        accounts_overdue,
        accounts_next_due,
        confirmation_statement_overdue,
        confirmation_statement_next_due
    FROM v_latest_profile
    UNION ALL
    SELECT
        company_number,
        snapshot_date,
        'snapshot',
        company_status,
        company_status_detail,
        accounts_next_due < snapshot_date,
        accounts_next_due,
        confirmation_statement_next_due < snapshot_date,
        confirmation_statement_next_due
    FROM company_snapshot
    WHERE company_number IN (SELECT company_number FROM accounts_balance_sheet)
)
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY company_number
    ORDER BY status_date DESC, status_source = 'api' DESC
) = 1;


-- Recent filings of the companies whose filing history was looked up
-- (filing_history.py, stage D step 3): did a director leave, or a lender
-- register a new charge, in the 12 months before the lookup?
-- Companies never looked up have no row here, so after the LEFT JOIN below
-- their answers are NULL (unknown), not FALSE.
CREATE OR REPLACE VIEW v_filing_signs AS
SELECT
    c.company_number,
    c.checked_on                                         AS filing_history_date,
    count(e.transaction_id) FILTER (WHERE e.type = 'TM01') > 0 AS director_left_12m,
    count(e.transaction_id) FILTER (WHERE e.type = 'MR01') > 0 AS new_charge_12m
FROM filing_history_checked AS c
LEFT JOIN filing_event AS e
    ON  e.company_number = c.company_number
    AND e.filing_date >  c.checked_on - INTERVAL 12 MONTH
    AND e.filing_date <= c.checked_on
GROUP BY c.company_number, c.checked_on;


-- One row per company with accounts, plus its status where we have one.
--
-- LEFT JOIN works like an Excel VLOOKUP from the ratios sheet into the
-- status sheet: every company in the ratios stays, and where no status is
-- known the status columns are NULL (VLOOKUP's #N/A).
-- An INNER JOIN would instead silently DROP those companies.
--
-- The company name exists in two sources. The profile's name is preferred
-- (it is the name today, even after a change of name); the name on the
-- accounts' cover page fills the gap for companies not looked up yet.
-- COALESCE(a, b) = "a, or b if a is empty", like Excel's IFERROR fallback.
-- r.* EXCLUDE (company_name) takes every ratio column except the name, so
-- the view does not end up with two columns called company_name.
CREATE OR REPLACE VIEW v_company_risk AS
SELECT
    r.* EXCLUDE (company_name),
    COALESCE(p.company_name, r.company_name) AS company_name,
    s.company_status,
    s.company_status_detail,
    -- A company whose accounts reached us AFTER the snapshot date has filed
    -- since, so the snapshot's "accounts overdue" is out of date.
    CASE WHEN s.status_source = 'snapshot' AND r.bulk_date > s.status_date
         THEN FALSE
         ELSE s.accounts_overdue
    END                            AS accounts_overdue,
    s.accounts_next_due,
    s.confirmation_statement_overdue,
    s.confirmation_statement_next_due,
    s.status_source,               -- 'api', 'snapshot', or NULL = unknown
    s.status_date,
    p.has_insolvency_history,      -- only the API has this one
    p.snapshot_date                AS profile_date,
    p.company_number IS NOT NULL   AS has_profile,  -- FALSE = not looked up in the API yet
    i.incorporation_date,          -- from the snapshot (for the first accounts' deadline)
    f.filing_history_date,         -- NULL = filing history not looked up
    f.director_left_12m,
    f.new_charge_12m
FROM v_latest_ratios AS r
LEFT JOIN v_latest_profile AS p
    ON p.company_number = r.company_number
LEFT JOIN v_latest_status AS s
    ON s.company_number = r.company_number
LEFT JOIN (
    SELECT company_number, max(incorporation_date) AS incorporation_date
    FROM company_snapshot
    WHERE company_number IN (SELECT company_number FROM accounts_balance_sheet)
    GROUP BY company_number
) AS i
    ON i.company_number = r.company_number
LEFT JOIN v_filing_signs AS f
    ON f.company_number = r.company_number;
