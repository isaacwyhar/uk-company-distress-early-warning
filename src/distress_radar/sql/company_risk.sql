-- Combine the two data sources into one row per company:
--   * financial ratios from the filed accounts   (v_latest_ratios)
--   * filing behaviour from the company profile  (company_profile table)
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


-- One row per company with accounts, plus its profile where we have one.
--
-- LEFT JOIN works like an Excel VLOOKUP from the ratios sheet into the
-- profile sheet: every company in the ratios stays, and where no profile
-- has been fetched yet the profile columns are NULL (VLOOKUP's #N/A).
-- An INNER JOIN would instead silently DROP those companies.
--
-- The company name exists in both sources. The profile's name is preferred
-- (it is the name today, even after a change of name); the name on the
-- accounts' cover page fills the gap for companies not looked up yet.
-- COALESCE(a, b) = "a, or b if a is empty", like Excel's IFERROR fallback.
-- r.* EXCLUDE (company_name) takes every ratio column except the name, so
-- the view does not end up with two columns called company_name.
CREATE OR REPLACE VIEW v_company_risk AS
SELECT
    r.* EXCLUDE (company_name),
    COALESCE(p.company_name, r.company_name) AS company_name,
    p.company_status,
    p.accounts_overdue,
    p.accounts_next_due,
    p.confirmation_statement_overdue,
    p.confirmation_statement_next_due,
    p.has_insolvency_history,
    p.snapshot_date                AS profile_date,
    p.company_number IS NOT NULL   AS has_profile   -- FALSE = not looked up yet
FROM v_latest_ratios AS r
LEFT JOIN v_latest_profile AS p
    ON p.company_number = r.company_number;
