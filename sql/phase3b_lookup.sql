-- Phase 3b look-ups on the pattern factory results (table pattern_results).
-- Run: python src/run_sql.py sql/phase3b_lookup.sql
-- Profit columns are pence per £1 (0.05 = 5p). best = best price across bookies, avg = average bookie.

-- Q1: Bundesliga over 2.5, every game: why it did not pass the factory's discover rules
SELECT "where", market, condition,
       n_discover, ROUND(gap_discover * 100, 1) AS gap_pts_discover,
       ROUND(season_share_discover, 2) AS seasons_beat_share,
       ROUND(profit_best_discover, 3) AS profit_best_discover,
       n_confirm, ROUND(gap_confirm * 100, 1) AS gap_pts_confirm,
       ROUND(profit_best_confirm, 3) AS profit_best_confirm,
       ROUND(profit_avg_confirm, 3) AS profit_avg_confirm,
       ROUND(z_confirm, 2) AS z_confirm
FROM pattern_results
WHERE "where" = 'Bundesliga' AND market = 'over 2.5' AND condition = 'every game';

-- Q2: Whole-league baselines that made money in BOTH periods at the best price
-- (no conditions at all, so no cherry-picking)
SELECT "where", market,
       n_discover, ROUND(profit_best_discover, 3) AS profit_best_discover,
       n_confirm,  ROUND(profit_best_confirm, 3)  AS profit_best_confirm,
       ROUND(profit_avg_confirm, 3) AS profit_avg_confirm,
       ROUND(z_confirm, 2) AS z_confirm
FROM pattern_results
WHERE condition = 'every game' AND profit_best_discover > 0 AND profit_best_confirm > 0
ORDER BY z_confirm DESC;

-- Q3: The favourites family: favourite bands, all leagues, both periods
SELECT "where", market, condition,
       n_discover, ROUND(profit_best_discover, 3) AS profit_best_discover,
       n_confirm,  ROUND(profit_best_confirm, 3)  AS profit_best_confirm,
       ROUND(profit_avg_confirm, 3) AS profit_avg_confirm,
       ROUND(z_confirm, 2) AS z_confirm
FROM pattern_results
WHERE "where" IN ('all leagues', 'top flights', 'lower tiers')
  AND condition IN ('big home fav', 'home fav', 'close game', 'away fav', 'big away fav')
  AND market IN ('home win', 'draw', 'away win')
ORDER BY "where", market, condition;
