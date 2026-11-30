"""Phase 3b: the pattern factory.

Tests thousands of simple patterns at once, honestly:
  1. Every match gets labels (features): who is favourite, how high the goals line is,
     each team's recent scoring and conceding, time of season, weekend or midweek.
  2. A pattern = where (all leagues / top flights / lower tiers / one league)
                 + a bet (over 2.5, under 2.5, home, draw, away)
                 + up to two labels (e.g. "home team hot" AND "big away favourite").
  3. DISCOVER on seasons 2015/16 to 2022/23. Rules written down BEFORE looking:
        at least 300 bets, happened 2+ points more often than the fair chance,
        beat fair in at least 60% of seasons, and made a profit at the best price.
  4. CONFIRM on 2023/24 to now (data the discovery never saw):
        at least 100 bets and still made a profit at the best price.
  5. LUCK CHECK: if discovery found nothing real, discovered patterns would pass the
     confirm test no more often than random patterns do. The script prints both rates.

Words used:
  fair chance   = bookie's implied chance with their cut removed
  gap           = how often it happened minus the fair chance, in points (2.0 = 2 percentage points)
  profit        = average profit per £1 at closing prices (0.03 = 3p per £1)
  best price    = best closing price across bookies (needs shopping around; optimistic)
  avg price     = average closing price (what a normal punter gets; realistic)
  z             = how many "standard errors" the confirm profit is above zero.
                  Above 2 is unlikely to be luck alone; below 1 could easily be luck.

Run from the project folder:  python src/pattern_factory.py
Results: printed, saved in the database table pattern_results, and in data/output/patterns.csv
"""
from itertools import combinations
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "db" / "football.duckdb"
OUT_DIR = ROOT / "data" / "output"

LAST_DISCOVER_SEASON = "2223"
RULES = dict(discover_min_n=300, discover_min_gap=0.02, discover_min_season_share=0.6,
             confirm_min_n=100)

FEATURES_SQL = """
WITH tg AS (   -- one row per team per match, with goals for and against
    SELECT m.match_id, m.match_date, l.country, m.home_team AS team,
           m.home_goals AS gf, m.away_goals AS ga
    FROM matches m JOIN leagues l USING (div) WHERE m.home_goals IS NOT NULL
    UNION ALL
    SELECT m.match_id, m.match_date, l.country, m.away_team, m.away_goals, m.home_goals
    FROM matches m JOIN leagues l USING (div) WHERE m.home_goals IS NOT NULL
),
form AS (      -- average of the team's previous 5 games (not including this one)
    SELECT match_id, team,
           AVG(gf) OVER w AS gf5, AVG(ga) OVER w AS ga5, COUNT(*) OVER w AS n5
    FROM tg
    WINDOW w AS (PARTITION BY country, team ORDER BY match_date
                 ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING)
),
px AS (        -- closing prices, one row per match
    SELECT match_id,
      MAX(price) FILTER (WHERE bookmaker='market_max' AND selection='over')  AS best_over,
      MAX(price) FILTER (WHERE bookmaker='market_avg' AND selection='over')  AS avg_over,
      MAX(price) FILTER (WHERE bookmaker='market_max' AND selection='under') AS best_under,
      MAX(price) FILTER (WHERE bookmaker='market_avg' AND selection='under') AS avg_under,
      MAX(price) FILTER (WHERE bookmaker='market_max' AND selection='home')  AS best_home,
      MAX(price) FILTER (WHERE bookmaker='market_avg' AND selection='home')  AS avg_home,
      MAX(price) FILTER (WHERE bookmaker='market_max' AND selection='draw')  AS best_draw,
      MAX(price) FILTER (WHERE bookmaker='market_avg' AND selection='draw')  AS avg_draw,
      MAX(price) FILTER (WHERE bookmaker='market_max' AND selection='away')  AS best_away,
      MAX(price) FILTER (WHERE bookmaker='market_avg' AND selection='away')  AS avg_away
    FROM odds WHERE timing = 'closing' GROUP BY match_id
)
SELECT
    m.match_id, m.season, m.league_name, m.tier,
    m.over25, m.result, m.fair_over25, m.fair_home, m.fair_draw, m.fair_away, px.*,
    CASE WHEN m.fair_home >= 0.60 THEN 'big home fav'  WHEN m.fair_home >= 0.45 THEN 'home fav'
         WHEN m.fair_away >= 0.60 THEN 'big away fav'  WHEN m.fair_away >= 0.45 THEN 'away fav'
         ELSE 'close game' END                                            AS favourite,
    CASE WHEN m.fair_over25 < 0.45 THEN 'low goals line'  WHEN m.fair_over25 < 0.55 THEN 'mid goals line'
         WHEN m.fair_over25 < 0.65 THEN 'high goals line' ELSE 'very high goals line' END AS goals_line,
    CASE WHEN h.gf5 >= 2 THEN 'home team scoring hot' WHEN h.gf5 <= 0.8 THEN 'home team scoring cold'
         ELSE 'home team scoring normal' END                              AS home_attack,
    CASE WHEN a.gf5 >= 2 THEN 'away team scoring hot' WHEN a.gf5 <= 0.8 THEN 'away team scoring cold'
         ELSE 'away team scoring normal' END                              AS away_attack,
    CASE WHEN h.ga5 >= 2 THEN 'home team leaky' WHEN h.ga5 <= 0.8 THEN 'home team tight'
         ELSE 'home team defence normal' END                              AS home_defence,
    CASE WHEN a.ga5 >= 2 THEN 'away team leaky' WHEN a.ga5 <= 0.8 THEN 'away team tight'
         ELSE 'away team defence normal' END                              AS away_defence,
    CASE WHEN month(m.match_date) IN (7, 8, 9) THEN 'season start (Jul-Sep)'
         WHEN month(m.match_date) IN (10, 11, 12) THEN 'autumn (Oct-Dec)'
         WHEN month(m.match_date) IN (1, 2, 3) THEN 'winter (Jan-Mar)'
         ELSE 'run-in (Apr-Jun)' END                                      AS season_part,
    CASE WHEN dayofweek(m.match_date) IN (0, 6) THEN 'weekend' ELSE 'midweek' END AS day_type
FROM matches_with_odds m
JOIN form h ON h.match_id = m.match_id AND h.team = m.home_team AND h.n5 = 5
JOIN form a ON a.match_id = m.match_id AND a.team = m.away_team AND a.n5 = 5
LEFT JOIN px ON px.match_id = m.match_id
WHERE m.home_goals IS NOT NULL AND m.fair_over25 IS NOT NULL AND m.fair_home IS NOT NULL
"""
FEATURES = ["favourite", "goals_line", "home_attack", "away_attack",
            "home_defence", "away_defence", "season_part", "day_type"]
MARKETS = {  # market: (won?, fair chance column, best price column, avg price column)
    "over 2.5":  (lambda d: d.over25,          "fair_over25", "best_over",  "avg_over"),
    "under 2.5": (lambda d: ~d.over25,         None,          "best_under", "avg_under"),
    "home win":  (lambda d: d.result == "H",   "fair_home",   "best_home",  "avg_home"),
    "draw":      (lambda d: d.result == "D",   "fair_draw",   "best_draw",  "avg_draw"),
    "away win":  (lambda d: d.result == "A",   "fair_away",   "best_away",  "avg_away"),
}


def long_table(df):
    """One row per match per market, with whether it won, its fair chance and profit at each price."""
    parts = []
    for market, (won_fn, fair_col, best_col, avg_col) in MARKETS.items():
        won = won_fn(df).astype(bool)
        fair = df[fair_col] if fair_col else 1 - df["fair_over25"]
        part = df[["season", "league_name", "tier"] + FEATURES].copy()
        part["market"] = market
        part["won"] = won.astype(int)
        part["fair"] = fair.astype(float)
        for kind, col in (("best", best_col), ("avg", avg_col)):
            price = pd.to_numeric(df[col], errors="coerce")
            part[f"p_{kind}"] = np.where(price.notna(), np.where(won, price - 1, -1.0), np.nan)
        parts.append(part)
    long = pd.concat(parts, ignore_index=True)
    long["p_best_sq"] = long["p_best"] ** 2
    long["period"] = np.where(long["season"] <= LAST_DISCOVER_SEASON, "discover", "confirm")
    long["scope_all"] = "all leagues"
    long["scope_tier"] = np.where(long["tier"] == 1, "top flights", "lower tiers")
    return long


def run_factory(long):
    specs = [[]] + [[f] for f in FEATURES] + [list(p) for p in combinations(FEATURES, 2)]
    out = []
    for scope in ("scope_all", "scope_tier", "league_name"):
        for spec in specs:
            keys = [scope, "market"] + spec
            g = long.groupby(keys + ["period"], observed=True).agg(
                n=("won", "size"), wins=("won", "sum"), fair=("fair", "sum"),
                pb=("p_best", "sum"), nb=("p_best", "count"), pb2=("p_best_sq", "sum"),
                pa=("p_avg", "sum"), na=("p_avg", "count"))
            s = long.groupby(keys + ["period", "season"], observed=True).agg(
                wins=("won", "mean"), fair=("fair", "mean"))
            s = (s["wins"] > s["fair"]).groupby(level=keys + ["period"]).agg(["sum", "size"])
            g = g.join(s.rename(columns={"sum": "seasons_beat", "size": "seasons"}))
            g = g.unstack("period")
            g.columns = [f"{a}_{b}" for a, b in g.columns]
            g = g.reset_index()
            g["where"] = g[scope]
            g["condition"] = g[spec].astype(str).agg(" + ".join, axis=1) if spec else "every game"
            out.append(g.drop(columns=[scope] + spec))
    res = pd.concat(out, ignore_index=True)

    for per in ("discover", "confirm"):
        n, nb, na = res[f"n_{per}"], res[f"nb_{per}"], res[f"na_{per}"]
        res[f"gap_{per}"] = (res[f"wins_{per}"] - res[f"fair_{per}"]) / n
        res[f"profit_best_{per}"] = res[f"pb_{per}"] / nb.replace(0, np.nan)
        res[f"profit_avg_{per}"] = res[f"pa_{per}"] / na.replace(0, np.nan)
        var = res[f"pb2_{per}"] / nb.replace(0, np.nan) - res[f"profit_best_{per}"] ** 2
        res[f"z_{per}"] = res[f"profit_best_{per}"] / np.sqrt(var / nb.replace(0, np.nan))
        res[f"season_share_{per}"] = res[f"seasons_beat_{per}"] / res[f"seasons_{per}"]

    # Baseline for each where + market = the "every game" pattern. A narrower pattern only
    # counts as NEW if it beats its own baseline by 2p+ per £1 in BOTH periods; otherwise it is
    # just a slice of an edge (or a loss) that already exists across the whole group.
    base = res[res["condition"] == "every game"].set_index(["where", "market"])
    for per in ("discover", "confirm"):
        b = base[f"profit_best_{per}"].rename(f"base_{per}")
        res = res.join(b, on=["where", "market"])
    res["adds_to_baseline"] = (
        (res["condition"] == "every game")
        | ((res["profit_best_discover"] - res["base_discover"] >= 0.02)
           & (res["profit_best_confirm"] - res["base_confirm"] >= 0.02)))

    r = RULES
    res["passed_discover"] = (
        (res["n_discover"] >= r["discover_min_n"]) & (res["gap_discover"] >= r["discover_min_gap"])
        & (res["season_share_discover"] >= r["discover_min_season_share"])
        & (res["profit_best_discover"] > 0))
    res["testable"] = res["n_confirm"] >= r["confirm_min_n"]
    res["passed_confirm"] = res["passed_discover"] & res["testable"] & (res["profit_best_confirm"] > 0)
    return res


def main():
    con = duckdb.connect(str(DB_PATH))
    print("Labelling matches...")
    df = con.execute(FEATURES_SQL).df()
    print(f"  {len(df):,} matches with 5 games of form for both teams and odds")
    long = long_table(df)
    print("Testing patterns...")
    res = run_factory(long)

    tested = int((res["n_discover"] >= RULES["discover_min_n"]).sum())
    found = int(res["passed_discover"].sum())
    found_testable = int((res["passed_discover"] & res["testable"]).sum())
    confirmed = int(res["passed_confirm"].sum())
    random_pool = res[(res["n_discover"] >= RULES["discover_min_n"]) & res["testable"]]
    random_rate = (random_pool["profit_best_confirm"] > 0).mean()
    found_rate = confirmed / found_testable if found_testable else float("nan")

    print(f"\nPatterns big enough to test: {tested:,}")
    print(f"Passed DISCOVER (2015/16-2022/23): {found:,}   (testable on newer seasons: {found_testable:,})")
    print(f"Passed CONFIRM  (2023/24-now):     {confirmed:,}")
    print("\nLUCK CHECK")
    print(f"  Discovered patterns that stayed profitable: {found_rate:.0%}")
    print(f"  Random patterns that were profitable:       {random_rate:.0%}")
    if found_testable and found_rate > random_rate + 0.10:
        print("  -> Discovery beats random by a clear margin: some patterns may be real.")
    else:
        print("  -> Discovery is not clearly better than random: treat any 'winners' as likely luck.")

    cols = ["where", "market", "condition", "n_discover", "gap_discover", "season_share_discover",
            "profit_best_discover", "n_confirm", "gap_confirm", "profit_best_confirm",
            "profit_avg_confirm", "z_confirm"]
    conf = res[res["passed_confirm"]]
    slices = int((~conf["adds_to_baseline"]).sum())
    top = conf[conf["adds_to_baseline"]].sort_values("z_confirm", ascending=False)[cols].head(25)
    pd.set_option("display.width", 250, "display.max_columns", 20, "display.max_colwidth", 60)
    print(f"\n({slices} confirmed patterns were hidden because they are just slices of a wider pattern")
    print("  in the same league and market, and add nothing on top of it.)")
    print("\nTOP CONFIRMED PATTERNS (highest z first):")
    if top.empty:
        print("  none")
    else:
        show = top.copy()
        for c in ("gap_discover", "gap_confirm"):
            show[c] = (show[c] * 100).round(1)
        for c in ("season_share_discover", "profit_best_discover", "profit_best_confirm",
                  "profit_avg_confirm", "z_confirm"):
            show[c] = show[c].round(3 if "profit" in c else 2)
        print(show.to_string(index=False))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    keep = res[["where", "market", "condition"] + [c for c in res.columns if c.endswith(("_discover", "_confirm"))]
               + ["adds_to_baseline", "passed_discover", "testable", "passed_confirm"]]
    keep.to_csv(OUT_DIR / "patterns.csv", index=False)
    con.register("res_df", keep)
    con.execute("CREATE OR REPLACE TABLE pattern_results AS SELECT * FROM res_df")
    con.close()
    print(f"\nAll {len(keep):,} patterns saved to data/output/patterns.csv and the table pattern_results.")
    gate = "PASSED" if confirmed and found_rate > random_rate + 0.10 else "done (no pattern clearly beat luck)"
    print(f"Phase 3b: {gate}")


if __name__ == "__main__":
    main()
