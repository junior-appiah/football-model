"""Phase 2: load the football-data.co.uk files into the database.

Builds these tables in db/football.duckdb:
  leagues           one row per division (E0 = Premier League ...)
  matches           one row per match: date, teams, half-time and full-time goals, referee
  team_match_stats  one row per team per match: shots, shots on target, corners, fouls, cards
  odds              one row per bookmaker per market per selection per match (opening or closing)
  teams             every team name seen, with the leagues and seasons it played in
  matches_with_odds a ready-made view: each match with fair over 2.5 and result probabilities

Words used:
  opening odds  = prices collected before the weekend (football-data notes the time)
  closing odds  = prices just before kick-off (the sharpest prices; best for testing)
  fair chance   = the bookie's implied chance with the margin (their cut) taken out

Run from the project folder (with (.venv) switched on):
  python src/load_matches.py
"""
import re
import sys
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "football-data"
DB_PATH = ROOT / "db" / "football.duckdb"

LEAGUES = [
    # div, country, name, tier, wave
    ("E0", "England", "Premier League", 1, 1),
    ("E1", "England", "Championship", 2, 1),
    ("E2", "England", "League One", 3, 1),
    ("E3", "England", "League Two", 4, 1),
    ("EC", "England", "National League", 5, 2),
    ("SP1", "Spain", "La Liga", 1, 1),
    ("SP2", "Spain", "Segunda Division", 2, 2),
    ("D1", "Germany", "Bundesliga", 1, 1),
    ("D2", "Germany", "2. Bundesliga", 2, 2),
    ("I1", "Italy", "Serie A", 1, 1),
    ("I2", "Italy", "Serie B", 2, 2),
    ("F1", "France", "Ligue 1", 1, 1),
    ("F2", "France", "Ligue 2", 2, 2),
    ("N1", "Netherlands", "Eredivisie", 1, 4),
    ("B1", "Belgium", "Belgian Pro League", 1, 4),
    ("P1", "Portugal", "Liga Portugal", 1, 4),
    ("T1", "Turkey", "Turkish Super Lig", 1, 4),
    ("G1", "Greece", "Greek Super League", 1, 4),
    ("SC0", "Scotland", "Scottish Premiership", 1, 4),
    ("SC1", "Scotland", "Scottish Championship", 2, 4),
]

# football-data column -> our column name
MATCH_COLS = {
    "Date": "date_text", "Time": "kickoff_time", "HomeTeam": "home_team", "AwayTeam": "away_team",
    "FTHG": "home_goals", "FTAG": "away_goals", "FTR": "result",
    "HTHG": "home_goals_ht", "HTAG": "away_goals_ht", "HTR": "result_ht", "Referee": "referee",
}
STAT_COLS = {  # (home column, away column) -> stat name
    ("HS", "AS"): "shots", ("HST", "AST"): "shots_on_target", ("HF", "AF"): "fouls",
    ("HC", "AC"): "corners", ("HY", "AY"): "yellows", ("HR", "AR"): "reds",
}
BOOKIES = {
    "B365": "bet365", "PS": "pinnacle", "P": "pinnacle", "WH": "william_hill", "BW": "bet_win",
    "IW": "interwetten", "VC": "bet_victor", "BF": "betfair", "BFE": "betfair_exchange",
    "1XB": "1xbet", "LB": "ladbrokes", "Max": "market_max", "Avg": "market_avg",
    "BbMx": "market_max", "BbAv": "market_avg",
}
# Result odds: e.g. B365H, PSCH (C = closing), AvgCA
RESULT_RE = re.compile(r"^(B365|PS|WH|BW|IW|VC|BFE|BF|1XB|LB|Max|Avg|BbMx|BbAv)(C?)([HDA])$")
# Over/under 2.5 odds: e.g. B365>2.5, PC<2.5, AvgC>2.5, BbAv>2.5
OU_RE = re.compile(r"^(B365|P|PS|Max|Avg|BbMx|BbAv|BFE)(C?)([<>])2\.5$")
SELECTION = {"H": "home", "D": "draw", "A": "away", ">": "over", "<": "under"}


# Flags already checked by hand: not data errors.
KNOWN_OK_NO_SCORE = {("1819", "G1", "Panathinaikos", "Olympiakos"),   # no score in file (abandoned/awarded)
                     ("2526", "F2", "Bastia", "Red Star")}
KNOWN_OK_FEW_GAMES = {("2021", "EC", "Dover Athletic")}               # stopped playing, results expunged


def read_one(path):
    """Read one CSV, coping with old files that are not UTF-8 and with stray empty columns."""
    for enc in ("utf-8-sig", "latin-1"):
        try:
            df = pd.read_csv(path, encoding=enc, dtype=str, on_bad_lines="skip")
            break
        except UnicodeDecodeError:
            continue
    df.columns = [str(c).strip() for c in df.columns]
    df = df.loc[:, [c for c in df.columns if c and not c.startswith("Unnamed")]]
    df = df[df.get("HomeTeam").notna() & (df.get("HomeTeam").str.strip() != "")]
    df["season"] = path.parent.name
    df["div"] = path.stem
    return df


def build(files):
    frames = [read_one(f) for f in files]
    file_rows = {(f.parent.name, f.stem): len(df) for f, df in zip(files, frames)}
    raw = pd.concat(frames, ignore_index=True, sort=False)

    # ---- matches ----
    m = pd.DataFrame({"season": raw["season"], "div": raw["div"]})
    for src, dst in MATCH_COLS.items():
        m[dst] = raw[src].str.strip() if src in raw else None
    m["match_date"] = pd.to_datetime(m["date_text"], dayfirst=True, format="mixed", errors="coerce").dt.date
    for c in ("home_goals", "away_goals", "home_goals_ht", "away_goals_ht"):
        m[c] = pd.to_numeric(m[c], errors="coerce").astype("Int64")
    m["match_id"] = (m["div"] + "_" + m["match_date"].astype(str) + "_" + m["home_team"] + "_" + m["away_team"])
    m = m.drop(columns=["date_text"])

    # ---- team stats (one row per team per match) ----
    rows = []
    for side, other in (("home", "away"), ("away", "home")):
        part = pd.DataFrame({"match_id": m["match_id"], "team": m[f"{side}_team"],
                             "opponent": m[f"{other}_team"], "venue": side})
        for (hcol, acol), name in STAT_COLS.items():
            own, opp = (hcol, acol) if side == "home" else (acol, hcol)
            part[name] = pd.to_numeric(raw[own], errors="coerce") if own in raw else None
            part[f"{name}_against"] = pd.to_numeric(raw[opp], errors="coerce") if opp in raw else None
        rows.append(part)
    stats = pd.concat(rows, ignore_index=True)

    # ---- odds (long format) ----
    odds_parts = []
    for col in raw.columns:
        r, o = RESULT_RE.match(col), OU_RE.match(col)
        if not (r or o):
            continue
        hit = r or o
        price = pd.to_numeric(raw[col], errors="coerce")
        keep = price.notna() & (price > 1)
        if not keep.any():
            continue
        odds_parts.append(pd.DataFrame({
            "match_id": m.loc[keep, "match_id"],
            "bookmaker": BOOKIES[hit.group(1)],
            "market": "result" if r else "over_under_2_5",
            "selection": SELECTION[hit.group(3)],
            "timing": "closing" if hit.group(2) == "C" else "opening",
            "price": price[keep],
        }))
    odds = pd.concat(odds_parts, ignore_index=True)
    # market_max / market_avg exist under two names in different years: keep one row each
    odds = odds.drop_duplicates(["match_id", "bookmaker", "market", "selection", "timing"])
    return m, stats, odds, file_rows


def main():
    files = sorted(RAW.glob("*/*.csv"))
    if not files:
        print("No files in data/raw/football-data/. Run python src/download_football_data.py first.")
        sys.exit(1)
    print(f"Reading {len(files)} files...")
    m, stats, odds, file_rows = build(files)

    con = duckdb.connect(str(DB_PATH))
    con.register("m_df", m)
    con.register("s_df", stats)
    con.register("o_df", odds)
    con.register("l_df", pd.DataFrame(LEAGUES, columns=["div", "country", "league_name", "tier", "wave"]))
    con.execute("CREATE OR REPLACE TABLE leagues AS SELECT * FROM l_df")
    con.execute("CREATE OR REPLACE TABLE matches AS SELECT * FROM m_df ORDER BY match_date, div")
    con.execute("CREATE OR REPLACE TABLE team_match_stats AS SELECT * FROM s_df")
    con.execute("CREATE OR REPLACE TABLE odds AS SELECT * FROM o_df")
    con.execute("""
        CREATE OR REPLACE TABLE teams AS
        SELECT team, list(DISTINCT m.div ORDER BY m.div) AS divs,
               MIN(season) AS first_season, MAX(season) AS last_season, COUNT(*) AS matches
        FROM (SELECT home_team AS team, div, season FROM matches
              UNION ALL SELECT away_team, div, season FROM matches) m
        GROUP BY team
    """)
    # Fair chances: implied chance (1 / price) scaled so each market adds up to 100%.
    # Uses the best available source in this order: Pinnacle closing, market average closing,
    # Pinnacle opening, market average opening.
    con.execute("""
        CREATE OR REPLACE VIEW matches_with_odds AS
        WITH ranked AS (
            SELECT *, CASE
                WHEN bookmaker = 'pinnacle'   AND timing = 'closing' THEN 1
                WHEN bookmaker = 'market_avg' AND timing = 'closing' THEN 2
                WHEN bookmaker = 'pinnacle'   AND timing = 'opening' THEN 3
                WHEN bookmaker = 'market_avg' AND timing = 'opening' THEN 4 END AS pref
            FROM odds WHERE bookmaker IN ('pinnacle', 'market_avg')
        ),
        filtered AS (
            SELECT * FROM ranked
            QUALIFY pref = MIN(pref) OVER (PARTITION BY match_id, market)
        ),
        best AS (
            SELECT match_id, market,
                   ANY_VALUE(bookmaker || ' ' || timing)               AS source,
                   MAX(price) FILTER (WHERE selection = 'over')  AS p_over,
                   MAX(price) FILTER (WHERE selection = 'under') AS p_under,
                   MAX(price) FILTER (WHERE selection = 'home')  AS p_home,
                   MAX(price) FILTER (WHERE selection = 'draw')  AS p_draw,
                   MAX(price) FILTER (WHERE selection = 'away')  AS p_away
            FROM filtered
            GROUP BY match_id, market
        ),
        fair AS (
            SELECT match_id,
                MAX(CASE WHEN market = 'over_under_2_5'
                    THEN (1 / p_over) / (1 / p_over + 1 / p_under) END)                     AS fair_over25,
                MAX(CASE WHEN market = 'over_under_2_5' THEN source END)                    AS over25_source,
                MAX(CASE WHEN market = 'result'
                    THEN (1 / p_home) / (1 / p_home + 1 / p_draw + 1 / p_away) END)         AS fair_home,
                MAX(CASE WHEN market = 'result'
                    THEN (1 / p_draw) / (1 / p_home + 1 / p_draw + 1 / p_away) END)         AS fair_draw,
                MAX(CASE WHEN market = 'result'
                    THEN (1 / p_away) / (1 / p_home + 1 / p_draw + 1 / p_away) END)         AS fair_away
            FROM best GROUP BY match_id
        )
        SELECT m.*, l.league_name, l.country, l.tier,
               (m.home_goals + m.away_goals > 2)          AS over25,
               (m.home_goals > 0 AND m.away_goals > 0)    AS btts,
               f.fair_over25, f.over25_source, f.fair_home, f.fair_draw, f.fair_away
        FROM matches m
        LEFT JOIN leagues l USING (div)
        LEFT JOIN fair f USING (match_id)
    """)

    # ---------------- checks (the Phase 2 gate) ----------------
    problems = 0
    print("\nCHECK 1: rows in each file = rows loaded")
    loaded = dict(((s, d), n) for s, d, n in
                  con.execute("SELECT season, div, COUNT(*) FROM matches GROUP BY ALL").fetchall())
    bad = [(k, v, loaded.get(k, 0)) for k, v in file_rows.items() if loaded.get(k, 0) != v]
    if bad:
        problems += 1
        for (s, d), want, got in bad:
            print(f"  [FIX] {s} {d}: file has {want} rows, loaded {got}")
    else:
        print(f"  OK: all {len(file_rows)} files match")

    print("\nCHECK 2: matches with no readable date or score")
    bad_rows = [r for r in con.execute(
        "SELECT season, div, home_team, away_team FROM matches "
        "WHERE match_date IS NULL OR (home_goals IS NULL AND match_date < current_date - 3)").fetchall()
        if tuple(r) not in KNOWN_OK_NO_SCORE]
    n = len(bad_rows)
    if n:
        problems += 1
        print(f"  [FIX] {n} matches")
        con.sql("SELECT season, div, home_team, away_team, match_date FROM matches WHERE match_date IS NULL OR (home_goals IS NULL AND match_date < current_date - 3) LIMIT 10").show()
    else:
        print("  OK")

    print("\nCHECK 3: duplicate matches")
    n = con.execute("SELECT COUNT(*) FROM (SELECT match_id FROM matches GROUP BY match_id HAVING COUNT(*) > 1)").fetchall()[0][0]
    print("  OK" if n == 0 else f"  [FIX] {n} duplicated match_ids")
    problems += n > 0

    print("\nCHECK 4: a team under two names (a name that played far fewer games than its league-mates)")
    sql = """
        WITH t AS (
            SELECT season, div, team, COUNT(*) AS games
            FROM (SELECT season, div, home_team AS team FROM matches
                  UNION ALL SELECT season, div, away_team FROM matches) GROUP BY ALL
        ), med AS (SELECT season, div, median(games) AS typical FROM t GROUP BY ALL)
        SELECT t.season, t.div, t.team, t.games, med.typical
        FROM t JOIN med USING (season, div)
        WHERE t.games < 0.5 * med.typical
        ORDER BY t.season, t.div
    """
    rows = [r for r in con.execute(sql).fetchall() if (r[0], r[1], r[2]) not in KNOWN_OK_FEW_GAMES]
    if rows:
        problems += 1
        print("  [CHECK] these names look like variants; send them to Claude:")
        con.sql(sql).show()
    else:
        print("  OK")

    print("\nSummary by league (all seasons):")
    con.sql("""
        SELECT l.league_name, COUNT(DISTINCT m.season) AS seasons, COUNT(*) AS matches,
               ROUND(AVG(m.over25::INT), 3) AS over25_rate,
               ROUND(AVG(m.fair_over25), 3) AS avg_fair_over25_chance,
               ROUND(AVG((m.fair_over25 IS NOT NULL)::INT), 3) AS share_with_ou_odds
        FROM matches_with_odds m JOIN leagues l USING (div)
        GROUP BY l.league_name, l.tier ORDER BY MIN(l.div)
    """).show()
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchall()[0][0]
              for t in ("matches", "team_match_stats", "odds", "teams")}
    print("Rows: " + ", ".join(f"{k} {v:,}" for k, v in counts.items()))
    print("\nPhase 2 gate:", "PASSED" if problems == 0 else f"not yet ({problems} check(s) to look at)")
    con.close()


if __name__ == "__main__":
    main()
