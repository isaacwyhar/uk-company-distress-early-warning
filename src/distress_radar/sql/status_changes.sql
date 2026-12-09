-- Company status changes: the "outcomes" the early warnings should predict.
-- Runs after early_warning.sql. Needs the early_warning_history table.
--
-- The company_profile table keeps one snapshot per company per day it was
-- looked up. Comparing each snapshot with the company's PREVIOUS snapshot
-- shows what changed, e.g. "active" -> "liquidation".
--
-- Two honest limits:
--   * We only see a change when we look the company up again (currently
--     every 30 days for the riskiest companies), so detected_on can be up
--     to a month after the real event. days_between_snapshots shows the gap.
--   * Only companies we have looked up at least twice can show a change.

CREATE OR REPLACE VIEW v_status_changes AS
WITH history AS (
    -- LAG(x) = "the value of x in the previous row" of the same company,
    -- like referring to the cell one row up in Excel, after sorting by date.
    SELECT
        company_number,
        snapshot_date,
        company_name,
        company_status,
        company_status_detail,
        has_insolvency_history,
        LAG(snapshot_date)          OVER w AS previous_snapshot_date,
        LAG(company_status)         OVER w AS previous_status,
        LAG(company_status_detail)  OVER w AS previous_status_detail,
        LAG(has_insolvency_history) OVER w AS previous_insolvency_history
    FROM company_profile
    WINDOW w AS (PARTITION BY company_number ORDER BY snapshot_date)
),
changes AS (
    SELECT
        *,
        -- What kind of change it was. The order of the WHENs matters:
        -- the first one that matches wins.
        CASE
            WHEN company_status IN ('liquidation', 'receivership', 'administration',
                                    'voluntary-arrangement', 'insolvency-proceedings')
                THEN 'insolvency'
            WHEN has_insolvency_history AND NOT COALESCE(previous_insolvency_history, FALSE)
                THEN 'insolvency'
            WHEN company_status = 'dissolved'
                THEN 'dissolved'
            WHEN company_status_detail = 'active-proposal-to-strike-off'
                THEN 'strike_off_proposed'
            WHEN previous_status_detail = 'active-proposal-to-strike-off'
              OR previous_status IN ('liquidation', 'receivership', 'administration',
                                     'voluntary-arrangement', 'insolvency-proceedings')
                THEN 'back_to_normal'
            ELSE 'other'
        END AS event_type
    FROM history
    -- The first snapshot has nothing to compare with.
    -- IS DISTINCT FROM is "<>" that also treats NULL -> value as a change.
    WHERE previous_snapshot_date IS NOT NULL
      AND (   company_status         IS DISTINCT FROM previous_status
           OR company_status_detail  IS DISTINCT FROM previous_status_detail
           OR has_insolvency_history IS DISTINCT FROM previous_insolvency_history)
)
SELECT
    c.company_number,
    c.company_name,
    c.event_type,
    c.event_type = 'insolvency'                    AS is_insolvency_event,
    c.previous_snapshot_date                       AS last_seen_before,
    c.snapshot_date                                AS detected_on,
    c.snapshot_date - c.previous_snapshot_date     AS days_between_snapshots,
    c.previous_status,
    c.company_status                               AS new_status,
    c.previous_status_detail,
    c.company_status_detail                        AS new_status_detail,
    -- The warning we had BEFORE the change was detected. Using today's
    -- warning would be circular: an insolvency status is itself a red flag.
    -- ASOF JOIN = "the latest history row strictly before detected_on",
    -- like an approximate-match VLOOKUP on a sorted date column.
    h.snapshot_date                                AS warning_date,
    h.risk_level                                   AS risk_level_before,
    h.red_flag_count                               AS red_flags_before,
    h.flags_triggered                              AS flags_before
FROM changes AS c
ASOF LEFT JOIN early_warning_history AS h
    ON  c.company_number = h.company_number
    AND c.snapshot_date > h.snapshot_date;
