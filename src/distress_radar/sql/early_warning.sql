-- Rule-based early-warning score: one row per company.
-- Runs after company_risk.sql, because it builds on v_company_risk.
--
-- Idea: no single number proves distress. Around 1 in 6 small UK companies
-- show net liabilities, often for years (e.g. funded by a director's loan).
-- What matters is several warning signs AT THE SAME TIME, so we add them up.
--
-- Every flag is TRUE (warning), FALSE (fine) or NULL (unknown: figure not
-- disclosed, or profile not fetched yet). Only TRUE adds to the score;
-- flags_known says how many of the 8 we could actually check, so that
-- "1 flag out of 2 checked" is not mistaken for "1 flag out of 8 checked".
--
-- Points per sign (stage D, from the back-test of 1,000 insolvencies; see
-- docs/report.md section 8). Signs are not equally strong, so each one is
-- worth points, about 1 point per 1.5 times higher odds of insolvency:
--   turned net liabilities      3   back-test: odds about 3.2 times higher
--   net assets halved           2   about 2.1 times
--   net liabilities             1   about 1.7 times
--   current ratio below 1       0   about 1.1 times, not clearly above 1 once
--                                   net assets are known: shown, not scored
--   accounts overdue            2   "no recent accounts" in the back-test:
--                                   about 2.4 times (the closest it measured)
--   confirmation stmt overdue   1   not back-tested yet: kept at 1
--   proposal to strike off      1   not back-tested yet: kept at 1
--   insolvency status           4   the event itself: enough for "high" alone
-- Levels: 4+ points high, 2-3 medium, 1 low, 0 none.
-- red_flag_count still counts the signs that fired, to explain a score.

CREATE OR REPLACE VIEW v_early_warning AS
WITH flags AS (
    SELECT
        *,
        -- From the accounts ------------------------------------------------
        -- The three net-asset flags are mutually exclusive on purpose.
        -- Going from +10 to -40 automatically also means "net liabilities"
        -- and "fell by more than half": one event, which must count once.
        -- (A first version counted it three times; found on real data.)
        turned_net_liabilities                         AS flag_turned_net_liabilities,
        -- Net liabilities that did NOT just appear (already negative last
        -- year, or no prior year to compare with).
        net_assets < 0 AND NOT COALESCE(turned_net_liabilities, FALSE)
                                                       AS flag_net_liabilities,
        -- Still positive, but fell by half or more (capped % change).
        net_assets >= 0 AND net_assets_change_pct_capped <= -0.5
                                                       AS flag_net_assets_halved,
        current_ratio < 1                              AS flag_current_ratio_below_1,
        -- From the company profile ----------------------------------------
        confirmation_statement_overdue                 AS flag_confirmation_statement_overdue,
        accounts_overdue                               AS flag_accounts_overdue,
        -- Formal insolvency statuses from the API's company_status list.
        CASE WHEN company_status IS NULL THEN NULL
             ELSE company_status IN ('liquidation', 'receivership', 'administration',
                                     'voluntary-arrangement', 'insolvency-proceedings')
        END                                            AS flag_insolvency_status,
        -- Companies House has proposed to strike the company off the register
        -- (usually for filings not made). Still "active", so it is not an
        -- insolvency status, but it is the registrar acting, one step beyond
        -- "overdue". It often comes with an overdue flag; both count, on purpose
        -- (week 8 decision): the proposal is a stronger sign than the delay.
        CASE WHEN company_status IS NULL THEN NULL
             ELSE COALESCE(company_status_detail = 'active-proposal-to-strike-off', FALSE)
        END                                            AS flag_strike_off_proposal
    FROM v_company_risk
)
SELECT
    *,

    -- Score: points per TRUE flag (table at the top). COALESCE(x, 0) treats
    -- unknown as 0 for the sum only; it does not pretend the flag was checked.
      3 * COALESCE(flag_turned_net_liabilities::INT, 0)
    + 2 * COALESCE(flag_net_assets_halved::INT, 0)
    + 1 * COALESCE(flag_net_liabilities::INT, 0)
    + 0 * COALESCE(flag_current_ratio_below_1::INT, 0)
    + 2 * COALESCE(flag_accounts_overdue::INT, 0)
    + 1 * COALESCE(flag_confirmation_statement_overdue::INT, 0)
    + 1 * COALESCE(flag_strike_off_proposal::INT, 0)
    -- A formal insolvency status is already the event we want to warn
    -- about: worth the full "high" threshold on its own.
    + 4 * COALESCE(flag_insolvency_status::INT, 0)    AS risk_points,

    -- How many signs fired, whatever their points (for explaining a score).
      COALESCE(flag_turned_net_liabilities::INT, 0)
    + COALESCE(flag_net_liabilities::INT, 0)
    + COALESCE(flag_current_ratio_below_1::INT, 0)
    + COALESCE(flag_net_assets_halved::INT, 0)
    + COALESCE(flag_confirmation_statement_overdue::INT, 0)
    + COALESCE(flag_accounts_overdue::INT, 0)
    + COALESCE(flag_insolvency_status::INT, 0)
    + COALESCE(flag_strike_off_proposal::INT, 0)      AS red_flag_count,

    -- Coverage: how many flags could be evaluated (not NULL).
      (flag_turned_net_liabilities IS NOT NULL)::INT
    + (flag_net_liabilities IS NOT NULL)::INT
    + (flag_current_ratio_below_1 IS NOT NULL)::INT
    + (flag_net_assets_halved IS NOT NULL)::INT
    + (flag_confirmation_statement_overdue IS NOT NULL)::INT
    + (flag_accounts_overdue IS NOT NULL)::INT
    + (flag_insolvency_status IS NOT NULL)::INT
    + (flag_strike_off_proposal IS NOT NULL)::INT     AS flags_known,

    -- Human-readable list of the flags that fired, for explaining a score.
    -- CONCAT_WS skips NULLs, and CASE without ELSE gives NULL when FALSE.
    CONCAT_WS(', ',
        CASE WHEN flag_turned_net_liabilities         THEN 'turned net liabilities' END,
        CASE WHEN flag_net_liabilities                THEN 'net liabilities' END,
        CASE WHEN flag_current_ratio_below_1          THEN 'current ratio < 1' END,
        CASE WHEN flag_net_assets_halved              THEN 'net assets halved' END,
        CASE WHEN flag_confirmation_statement_overdue THEN 'confirmation statement overdue' END,
        CASE WHEN flag_accounts_overdue               THEN 'accounts overdue' END,
        CASE WHEN flag_insolvency_status              THEN 'insolvency status' END,
        CASE WHEN flag_strike_off_proposal            THEN 'proposal to strike off' END
    )                                                 AS flags_triggered,

    -- Bands for filtering and charts. Medium starts at 2 points: one strong
    -- sign (turned net liabilities, net assets halved, accounts overdue) or
    -- two weaker ones. In the back-test "2+ points" caught about twice as
    -- many failures as the old "2+ signs", at a higher hit rate.
    CASE
        WHEN risk_points >= 4                         THEN 'high'
        WHEN risk_points >= 2                         THEN 'medium'
        WHEN risk_points = 1                          THEN 'low'
        ELSE 'none'
    END                                               AS risk_level
FROM flags;
