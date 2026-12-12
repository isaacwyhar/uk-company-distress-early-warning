-- Financial ratios, built as VIEWS on top of accounts_balance_sheet.
--
-- A view is a saved SELECT query that behaves like a table. It stores no
-- data of its own: every time you query it, it recalculates from the
-- underlying table, like an Excel column made of formulas. That means:
--   * new daily data shows up in the ratios automatically;
--   * we never change the original table (safe for the cached database).
--
-- Two SQL habits used throughout:
--   * NULLIF(x, 0) turns 0 into NULL, so "divide by zero" gives NULL
--     (= "not meaningful") instead of an error.
--   * Any calculation with a NULL input returns NULL. A company that did
--     not disclose cash gets cash_ratio = NULL, not 0. That is deliberate:
--     "unknown" must not look like "no cash".


-- clamp(x, low, high): squeeze a value into [low, high], keeping NULL as NULL.
-- Why not just LEAST(GREATEST(x, low), high)? Because in DuckDB
-- LEAST/GREATEST IGNORE NULLs: LEAST(NULL, 10) = 10. That would turn
-- "unknown" into "very liquid". The CASE protects against that.
-- A MACRO is a small reusable SQL function, like a named Excel formula.
CREATE OR REPLACE MACRO clamp(x, low, high) AS
    CASE WHEN x IS NULL THEN NULL ELSE LEAST(GREATEST(x, low), high) END;


-- View 1: one row per filed accounts document, with ratios added.
CREATE OR REPLACE VIEW v_accounts_ratios AS
SELECT
    company_number,
    company_name,          -- as written on the cover page of these accounts
    period_start,
    period_end,
    prior_period_end,
    bulk_date,
    source_file,

    -- Raw figures, kept next to the ratios so each ratio can be checked by hand.
    total_assets,
    current_assets,
    creditors_within_one_year,
    net_assets,
    net_assets_prior,
    cash,
    cash_prior,

    -- Working capital = current assets - creditors due within one year.
    current_assets - creditors_within_one_year                           AS net_current_assets,

    -- Liquidity: can short-term assets cover short-term debts? (< 1 = no)
    ROUND(current_assets / NULLIF(creditors_within_one_year, 0), 2)       AS current_ratio,
    ROUND(current_assets_prior / NULLIF(creditors_within_one_year_prior, 0), 2) AS current_ratio_prior,

    -- Stricter test: cash alone against short-term debts.
    ROUND(cash / NULLIF(creditors_within_one_year, 0), 2)                 AS cash_ratio,

    -- Share of total assets financed by short-term debt (higher = riskier).
    ROUND(creditors_within_one_year / NULLIF(total_assets, 0), 2)         AS short_term_debt_to_assets,

    -- Year-on-year movements.
    net_assets - net_assets_prior                                         AS net_assets_change,
    -- ABS() in the denominator keeps the sign meaningful when last year was negative.
    ROUND((net_assets - net_assets_prior) / NULLIF(ABS(net_assets_prior), 0), 4) AS net_assets_change_pct,
    cash - cash_prior                                                     AS cash_change,

    -- Capped ("winsorised") copies for averages, charts and models.
    -- A company with £1 of short-term creditors can show a current ratio of
    -- 46,286, which would swamp any average. Above 10 a company is "very
    -- liquid" either way, so capping loses no distress signal (distress
    -- lives at the LOW end). The uncapped columns above stay for checking.
    clamp(ROUND(current_assets / NULLIF(creditors_within_one_year, 0), 2), 0, 10) AS current_ratio_capped,
    clamp(ROUND(cash / NULLIF(creditors_within_one_year, 0), 2), 0, 10)           AS cash_ratio_capped,
    -- Movements vs a near-zero prior year explode the same way; cap at ±1,000%.
    clamp(ROUND((net_assets - net_assets_prior) / NULLIF(ABS(net_assets_prior), 0), 4), -10, 10)
                                                                          AS net_assets_change_pct_capped,

    -- Flags (TRUE / FALSE / NULL if unknown).
    net_assets < 0                                                        AS is_net_liabilities,
    net_assets < 0 AND net_assets_prior >= 0                              AS turned_net_liabilities,
    current_assets < creditors_within_one_year                            AS is_net_current_liabilities
FROM accounts_balance_sheet;


-- View 2: only the most recent accounts for each company.
-- A company can appear more than once (e.g. amended accounts, or two years
-- of filings once the database builds up history). For "how is this
-- company doing now?" we want just the latest one.
CREATE OR REPLACE VIEW v_latest_ratios AS
SELECT *
FROM v_accounts_ratios
-- ROW_NUMBER numbers each company's rows 1, 2, 3... newest first
-- (latest period end; if tied, the most recently published file).
-- QUALIFY keeps only row number 1, i.e. the newest per company.
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY company_number
    ORDER BY period_end DESC, bulk_date DESC, source_file DESC
) = 1;
