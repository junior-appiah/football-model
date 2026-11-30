-- Phase 1 questions about your own betting.
-- Run all:      python src/run_sql.py sql/phase1_bet_log.sql
-- Run one (Q3): python src/run_sql.py sql/phase1_bet_log.sql 3
--
-- Words used below:
--   decimal odds      = total you get back per £1, stake included (495/1 = 496.0)
--   implied chance    = 1 / decimal odds (what the bookie's price says will happen)
--   hit rate          = share of legs that actually won
--   return per £1     = total returned / total staked (below 1.00 means you lost money overall)

-- Q1: Overall: how much in, how much back
SELECT
    COUNT(*)                                        AS bets,
    ROUND(SUM(stake), 2)                            AS staked_gbp,
    ROUND(SUM(returned), 2)                         AS returned_gbp,
    ROUND(SUM(returned) - SUM(stake), 2)            AS profit_gbp,
    ROUND(SUM(returned) / NULLIF(SUM(stake), 0), 2) AS return_per_1gbp
FROM my_bets
WHERE status <> 'pending';

-- Q2: Spend per month
SELECT
    strftime(placed_date, '%Y-%m')                  AS month,
    COUNT(*)                                        AS bets,
    ROUND(SUM(CASE WHEN free_bet THEN 0 ELSE stake END), 2) AS own_money_staked_gbp,
    ROUND(SUM(returned), 2)                         AS returned_gbp
FROM my_bets
GROUP BY month
ORDER BY month;

-- Q3: Hit rate by market vs what the odds implied
-- unique_picks counts each pick once, even if it sat in several slips.
-- hit_rate_priced and avg_implied_chance use only picks where the leg's odds were shown,
-- so the two are a fair comparison. Implied chance here still includes the bookie's margin.
WITH picks AS (
    SELECT match_date, home_team, away_team, market, selection, line, player_name, result,
           MIN(leg_odds) AS leg_odds
    FROM my_legs
    WHERE result IN ('won', 'lost')
    GROUP BY ALL
)
SELECT
    market,
    COUNT(*)                                        AS unique_picks,
    ROUND(AVG(CASE WHEN result = 'won' THEN 1.0 ELSE 0 END), 3) AS hit_rate_all,
    COUNT(leg_odds)                                 AS priced_picks,
    ROUND(AVG(CASE WHEN leg_odds IS NOT NULL THEN (result = 'won')::INT END), 3) AS hit_rate_priced,
    ROUND(AVG(1 / leg_odds), 3)                     AS avg_implied_chance
FROM picks
GROUP BY market
ORDER BY unique_picks DESC;

-- Q4: The killer legs: in bets you lost, which markets did the losing
SELECT
    l.market,
    COUNT(*)                                        AS losing_legs,
    COUNT(DISTINCT l.bet_id)                        AS bets_killed
FROM my_legs l
JOIN my_bets b USING (bet_id)
WHERE b.status = 'lost' AND l.result = 'lost'
GROUP BY l.market
ORDER BY losing_legs DESC;

-- Q5: Near misses: bets lost by exactly one leg, and what they would have paid
WITH lost_counts AS (
    SELECT bet_id, COUNT(*) FILTER (WHERE result = 'lost') AS legs_lost
    FROM my_legs
    GROUP BY bet_id
)
SELECT
    b.bet_id,
    b.placed_date,
    b.bet_type,
    b.total_odds_text                               AS odds,
    ROUND(b.stake * b.total_odds, 2)                AS would_have_paid_gbp,
    l.market                                        AS losing_market,
    COALESCE(l.player_name, l.selection)            AS losing_pick,
    l.home_team || ' v ' || l.away_team             AS game
FROM my_bets b
JOIN lost_counts c USING (bet_id)
JOIN my_legs l ON l.bet_id = b.bet_id AND l.result = 'lost'
WHERE b.status = 'lost' AND c.legs_lost = 1
ORDER BY would_have_paid_gbp DESC;

-- Q6: Does adding legs hurt? Results grouped by number of legs
SELECT
    CASE WHEN num_legs <= 2 THEN '1-2 legs'
         WHEN num_legs <= 4 THEN '3-4 legs'
         WHEN num_legs <= 8 THEN '5-8 legs'
         ELSE '9+ legs' END                         AS size,
    COUNT(*)                                        AS bets,
    SUM(CASE WHEN status = 'won' THEN 1 ELSE 0 END) AS won,
    ROUND(SUM(stake), 2)                            AS staked_gbp,
    ROUND(SUM(returned), 2)                         AS returned_gbp
FROM my_bets
WHERE status IN ('won', 'lost')
GROUP BY size
ORDER BY size;

-- Q7: Hit rate by league
SELECT
    league,
    COUNT(*)                                        AS legs,
    ROUND(AVG(CASE WHEN result = 'won' THEN 1.0 ELSE 0 END), 3) AS hit_rate,
    ROUND(AVG(1 / leg_odds), 3)                     AS avg_implied_chance
FROM my_legs
WHERE result IN ('won', 'lost')
GROUP BY league
ORDER BY legs DESC;

-- Q8: How close was each slip? Legs lost per slip
SELECT
    b.bet_id,
    b.placed_date,
    b.bet_type,
    b.total_odds_text                               AS odds,
    b.num_legs,
    COUNT(*) FILTER (WHERE l.result = 'lost')       AS legs_lost
FROM my_bets b
JOIN my_legs l USING (bet_id)
GROUP BY ALL
ORDER BY legs_lost, MAX(b.total_odds) DESC;
