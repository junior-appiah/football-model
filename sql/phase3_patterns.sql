-- Phase 3: simple pattern hunt.
-- Run all:      python src/run_sql.py sql/phase3_patterns.sql
-- Run one (Q3): python src/run_sql.py sql/phase3_patterns.sql 3
--
-- Every question has the same shape: how often did X actually happen, compared with
-- how often the odds said it would? And would betting it at real prices have made money?
--
-- Words used:
--   actual            = share of matches where it happened (0.55 = 55%)
--   fair              = the bookie's chance with their cut removed
--   gap               = actual minus fair (positive = it happened more than the odds said)
--   profit_per_1gbp   = average profit per £1 staked if you had bet it every time
--                       (-0.05 = you lose 5p per £1, +0.02 = you win 2p per £1)
--   avg price         = average of all bookies' closing prices (what a normal punter gets)
--   best price        = the best closing price across bookies (if you shopped around)
-- Closing prices are only in the files from 2019/20 onwards, so profit columns use those seasons.

-- Q1: Over and under 2.5 goals by league: actual vs fair, and profit at real prices
WITH p AS (
    SELECT match_id,
        MAX(price) FILTER (WHERE bookmaker = 'market_avg' AND timing = 'closing' AND selection = 'over')  AS avg_over,
        MAX(price) FILTER (WHERE bookmaker = 'market_avg' AND timing = 'closing' AND selection = 'under') AS avg_under,
        MAX(price) FILTER (WHERE bookmaker = 'market_max' AND timing = 'closing' AND selection = 'over')  AS best_over,
        MAX(price) FILTER (WHERE bookmaker = 'market_max' AND timing = 'closing' AND selection = 'under') AS best_under
    FROM odds WHERE market = 'over_under_2_5' GROUP BY match_id
)
SELECT
    m.league_name,
    COUNT(*)                                                         AS matches,
    ROUND(AVG(m.over25::INT), 3)                                     AS actual_over,
    ROUND(AVG(m.fair_over25), 3)                                     AS fair_over,
    ROUND(AVG(m.over25::INT) - AVG(m.fair_over25), 3)                AS gap,
    COUNT(p.avg_over)                                                AS priced,
    ROUND(AVG(CASE WHEN m.over25 THEN p.avg_over - 1 ELSE -1 END)
          FILTER (WHERE p.avg_over IS NOT NULL), 3)                  AS over_profit_avg_price,
    ROUND(AVG(CASE WHEN m.over25 THEN p.best_over - 1 ELSE -1 END)
          FILTER (WHERE p.best_over IS NOT NULL), 3)                 AS over_profit_best_price,
    ROUND(AVG(CASE WHEN NOT m.over25 THEN p.best_under - 1 ELSE -1 END)
          FILTER (WHERE p.best_under IS NOT NULL), 3)                AS under_profit_best_price
FROM matches_with_odds m
LEFT JOIN p USING (match_id)
WHERE m.home_goals IS NOT NULL
GROUP BY m.league_name
ORDER BY gap DESC;

-- Q2: Does it hold every season? Over 2.5 gap per league per season (the 3+ seasons rule)
SELECT
    league_name,
    COUNT(*)                                                         AS seasons,
    SUM((gap > 0)::INT)                                              AS seasons_over_beat_fair,
    ROUND(MIN(gap), 3)                                               AS worst_season_gap,
    ROUND(MAX(gap), 3)                                               AS best_season_gap,
    string_agg(season || ':' || CAST(ROUND(gap * 100, 1) AS VARCHAR), '  ' ORDER BY season) AS gap_in_points_by_season
FROM (
    SELECT league_name, season, AVG(over25::INT) - AVG(fair_over25) AS gap
    FROM matches_with_odds
    WHERE home_goals IS NOT NULL AND fair_over25 IS NOT NULL
    GROUP BY league_name, season
    HAVING COUNT(*) >= 100           -- skip the current season until it has enough games
)
GROUP BY league_name
ORDER BY seasons_over_beat_fair DESC;

-- Q3: Both teams to score (BTTS) rate by league. football-data has no BTTS odds, so this is
-- the real rate only. Compare it with the prices you see on Paddy Power.
SELECT
    league_name,
    COUNT(*)                                                         AS matches,
    ROUND(AVG(btts::INT), 3)                                         AS btts_rate,
    ROUND(AVG(btts::INT) FILTER (WHERE season >= '2324'), 3)         AS btts_rate_last_3_seasons,
    ROUND(1 / AVG(btts::INT), 2)                                     AS fair_decimal_odds
FROM matches_with_odds
WHERE home_goals IS NOT NULL
GROUP BY league_name
ORDER BY btts_rate DESC;

-- Q4: "Hot" games: both teams' last 5 matches averaged 3+ total goals. Does over 2.5 beat the odds?
WITH team_games AS (
    SELECT match_id, match_date, home_team AS team, home_goals + away_goals AS total FROM matches WHERE home_goals IS NOT NULL
    UNION ALL
    SELECT match_id, match_date, away_team, home_goals + away_goals FROM matches WHERE home_goals IS NOT NULL
),
form AS (
    SELECT match_id, team,
        AVG(total) OVER w   AS last5_avg_goals,
        COUNT(*)   OVER w   AS games_counted
    FROM team_games
    WINDOW w AS (PARTITION BY team ORDER BY match_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING)
),
p AS (
    SELECT match_id,
        MAX(price) FILTER (WHERE bookmaker = 'market_max' AND timing = 'closing' AND selection = 'over') AS best_over
    FROM odds WHERE market = 'over_under_2_5' GROUP BY match_id
)
SELECT
    CASE WHEN h.last5_avg_goals >= 3 AND a.last5_avg_goals >= 3 THEN '1 both teams 3+'
         WHEN h.last5_avg_goals >= 3 OR  a.last5_avg_goals >= 3 THEN '2 one team 3+'
         WHEN h.last5_avg_goals <  2 AND a.last5_avg_goals <  2 THEN '4 both under 2'
         ELSE '3 in between' END                                     AS form_group,
    COUNT(*)                                                         AS matches,
    ROUND(AVG(m.over25::INT), 3)                                     AS actual_over,
    ROUND(AVG(m.fair_over25), 3)                                     AS fair_over,
    ROUND(AVG(m.over25::INT) - AVG(m.fair_over25), 3)                AS gap,
    ROUND(AVG(CASE WHEN m.over25 THEN p.best_over - 1 ELSE -1 END)
          FILTER (WHERE p.best_over IS NOT NULL), 3)                 AS over_profit_best_price
FROM matches_with_odds m
JOIN form h ON h.match_id = m.match_id AND h.team = m.home_team
JOIN form a ON a.match_id = m.match_id AND a.team = m.away_team
LEFT JOIN p ON p.match_id = m.match_id
WHERE h.games_counted = 5 AND a.games_counted = 5 AND m.fair_over25 IS NOT NULL
GROUP BY form_group
ORDER BY form_group;

-- Q5: Home, draw, away by league: actual vs fair, and profit backing each at the best price
WITH p AS (
    SELECT match_id,
        MAX(price) FILTER (WHERE selection = 'home') AS best_home,
        MAX(price) FILTER (WHERE selection = 'draw') AS best_draw,
        MAX(price) FILTER (WHERE selection = 'away') AS best_away
    FROM odds WHERE market = 'result' AND bookmaker = 'market_max' AND timing = 'closing'
    GROUP BY match_id
)
SELECT
    m.league_name, m.tier,
    ROUND(AVG((m.result = 'H')::INT) - AVG(m.fair_home), 3)          AS home_gap,
    ROUND(AVG((m.result = 'D')::INT) - AVG(m.fair_draw), 3)          AS draw_gap,
    ROUND(AVG((m.result = 'A')::INT) - AVG(m.fair_away), 3)          AS away_gap,
    ROUND(AVG(CASE WHEN m.result = 'H' THEN p.best_home - 1 ELSE -1 END) FILTER (WHERE p.best_home IS NOT NULL), 3) AS home_profit,
    ROUND(AVG(CASE WHEN m.result = 'D' THEN p.best_draw - 1 ELSE -1 END) FILTER (WHERE p.best_draw IS NOT NULL), 3) AS draw_profit,
    ROUND(AVG(CASE WHEN m.result = 'A' THEN p.best_away - 1 ELSE -1 END) FILTER (WHERE p.best_away IS NOT NULL), 3) AS away_profit
FROM matches_with_odds m
LEFT JOIN p USING (match_id)
WHERE m.home_goals IS NOT NULL AND m.fair_home IS NOT NULL
GROUP BY m.league_name, m.tier
ORDER BY m.tier, m.league_name;

-- Q6: Referees (English leagues have referee names): total cards per game.
-- Card odds are not in this data, so this is groundwork for the cards model in Phase 4-5.
WITH g AS (
    SELECT m.match_id, m.referee, m.div,
           SUM(s.yellows + 2 * s.reds) AS card_points,
           SUM(s.yellows + s.reds)     AS cards
    FROM matches m JOIN team_match_stats s USING (match_id)
    WHERE m.referee IS NOT NULL AND m.season >= '2324'
    GROUP BY ALL
),
league_avg AS (SELECT div, AVG(cards) AS league_cards FROM g GROUP BY div)
SELECT * FROM (
    SELECT g.referee, COUNT(*) AS games, ROUND(AVG(g.cards), 2) AS cards_per_game,
           ROUND(AVG(g.cards) - AVG(l.league_cards), 2) AS vs_league_avg,
           ROUND(AVG((g.cards >= 5)::INT), 3) AS share_5plus_cards
    FROM g JOIN league_avg l USING (div)
    GROUP BY g.referee HAVING COUNT(*) >= 30
)
ORDER BY vs_league_avg DESC
LIMIT 15;

-- Q7: Early season (each team's first 6 games) vs the rest: are the odds less accurate early on?
WITH numbered AS (
    SELECT match_id, season,
        ROW_NUMBER() OVER (PARTITION BY season, div, home_team ORDER BY match_date) AS home_game_no
    FROM matches
)
SELECT
    CASE WHEN n.home_game_no <= 3 THEN 'early (first ~6 rounds)' ELSE 'rest of season' END AS part,
    COUNT(*)                                                         AS matches,
    ROUND(AVG(m.over25::INT) - AVG(m.fair_over25), 3)                AS over25_gap,
    ROUND(AVG((m.result = 'H')::INT) - AVG(m.fair_home), 3)          AS home_gap,
    ROUND(AVG((m.result = 'D')::INT) - AVG(m.fair_draw), 3)          AS draw_gap
FROM matches_with_odds m JOIN numbered n USING (match_id)
WHERE m.home_goals IS NOT NULL AND m.fair_over25 IS NOT NULL
GROUP BY part;

-- Q8: Your own picks vs the market. For your legs in model leagues: how often did they win,
-- and what fair chance did the market give them?
WITH legs AS (
    SELECT l.market, l.selection, l.result, k.match_id, l.home_team, l.away_team
    FROM my_legs l
    JOIN leg_match_links k USING (match_date, home_team, away_team)
    WHERE l.result IN ('won', 'lost')
)
SELECT
    CASE WHEN legs.market = 'over_under_goals' THEN 'over 2.5'
         WHEN legs.market = 'result' AND legs.selection = 'Draw' THEN 'result: draw'
         WHEN legs.market = 'result' AND legs.selection = legs.home_team THEN 'result: home win'
         WHEN legs.market = 'result' AND legs.selection = legs.away_team THEN 'result: away win'
         ELSE legs.market END                                        AS your_pick,
    COUNT(*)                                                         AS legs,
    ROUND(AVG((legs.result = 'won')::INT), 3)                        AS your_hit_rate,
    ROUND(AVG(CASE
        WHEN legs.market = 'over_under_goals' THEN m.fair_over25
        WHEN legs.selection = 'Draw' THEN m.fair_draw
        WHEN legs.selection = legs.home_team THEN m.fair_home
        WHEN legs.selection = legs.away_team THEN m.fair_away END), 3) AS market_fair_chance
FROM legs JOIN matches_with_odds m USING (match_id)
GROUP BY your_pick
ORDER BY legs DESC;
