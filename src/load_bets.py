"""Phase 1: load your bet log into the database.

What it does, step by step:
  1. Reads data/bets/my_bets.csv and data/bets/my_legs.csv as plain text.
  2. Cleans them with SQL: turns fractional odds (495/1, evens) into decimal odds,
     turns UK dates (02/11/2026) into real dates, lower-cases words like "Won".
  3. Saves two tables, my_bets and my_legs, in db/football.duckdb.
  4. Runs checks and tells you about anything that looks wrong.

Run from the project folder:
  python src/load_bets.py            (your real bets)
  python src/load_bets.py --example  (the made-up example bets, to test)
"""
import argparse
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "db" / "football.duckdb"
BETS_DIR = ROOT / "data" / "bets"

BET_COLS = ["bet_id", "placed_date", "bookie", "bet_type", "stake", "total_odds",
            "num_legs", "status", "returned", "free_bet", "notes"]
LEG_COLS = ["bet_id", "leg_no", "match_date", "league", "home_team", "away_team",
            "market", "selection", "line", "player_name", "leg_odds", "result", "notes"]

# SQL snippet: turn odds text into decimal odds.
#   "495/1" -> 495 / 1 + 1 = 496.0   (decimal odds include your stake)
#   "evens" -> 2.0
#   "12.5"  -> 12.5
ODDS_SQL = """
CASE
    WHEN {c} IS NULL OR trim({c}) = '' THEN NULL
    WHEN lower(trim({c})) IN ('evens', 'evs', 'even') THEN 2.0
    WHEN {c} LIKE '%/%' THEN
        TRY_CAST(split_part({c}, '/', 1) AS DOUBLE)
        / NULLIF(TRY_CAST(split_part({c}, '/', 2) AS DOUBLE), 0) + 1
    ELSE TRY_CAST({c} AS DOUBLE)
END
"""

# SQL snippet: accept 2026-11-02 or 02/11/2026 (UK day/month/year).
DATE_SQL = """
COALESCE(
    TRY_STRPTIME(trim({c}), '%Y-%m-%d'),
    TRY_STRPTIME(trim({c}), '%d/%m/%Y'),
    TRY_STRPTIME(trim({c}), '%d/%m/%y')
)::DATE
"""


def text_columns(cols):
    """DuckDB 'columns' setting that reads every column as text first."""
    return "{" + ", ".join(f"'{c}': 'VARCHAR'" for c in cols) + "}"


def load(con, bets_file, legs_file):
    con.execute("DROP TABLE IF EXISTS my_legs")
    con.execute("DROP TABLE IF EXISTS my_bets")

    con.execute(f"""
        CREATE TABLE my_bets AS
        SELECT
            trim(bet_id)                               AS bet_id,
            {DATE_SQL.format(c='placed_date')}         AS placed_date,
            trim(bookie)                               AS bookie,
            lower(trim(bet_type))                      AS bet_type,
            TRY_CAST(replace(stake, '£', '') AS DOUBLE)    AS stake,
            total_odds                                 AS total_odds_text,
            {ODDS_SQL.format(c='total_odds')}          AS total_odds,
            TRY_CAST(num_legs AS INTEGER)              AS num_legs,
            lower(replace(trim(status), ' ', '_'))     AS status,
            COALESCE(TRY_CAST(replace(returned, '£', '') AS DOUBLE), 0) AS returned,
            lower(trim(COALESCE(free_bet, 'no'))) IN ('yes', 'y', 'true', '1') AS free_bet,
            notes
        FROM read_csv('{bets_file}', header = true, columns = {text_columns(BET_COLS)})
        WHERE bet_id IS NOT NULL AND trim(bet_id) <> ''
    """)

    con.execute(f"""
        CREATE TABLE my_legs AS
        SELECT
            trim(bet_id)                               AS bet_id,
            TRY_CAST(leg_no AS INTEGER)                AS leg_no,
            {DATE_SQL.format(c='match_date')}          AS match_date,
            trim(league)                               AS league,
            trim(home_team)                            AS home_team,
            trim(away_team)                            AS away_team,
            lower(trim(market))                        AS market,
            trim(selection)                            AS selection,
            TRY_CAST(line AS DOUBLE)                   AS line,
            NULLIF(trim(player_name), '')              AS player_name,
            leg_odds                                   AS leg_odds_text,
            {ODDS_SQL.format(c='leg_odds')}            AS leg_odds,
            lower(trim(result))                        AS result,
            notes
        FROM read_csv('{legs_file}', header = true, columns = {text_columns(LEG_COLS)})
        WHERE bet_id IS NOT NULL AND trim(bet_id) <> ''
    """)


def check(con):
    """Each check is a SQL query. If it returns rows, something needs fixing."""
    checks = {
        "Bets with a date I could not read (use 02/11/2026 or 2026-11-02)":
            "SELECT bet_id FROM my_bets WHERE placed_date IS NULL",
        "Bets with odds I could not read (use 495/1, evens or 12.5)":
            "SELECT bet_id, total_odds_text FROM my_bets WHERE total_odds IS NULL",
        "Bets with a status other than won / lost / void / cashed_out / pending":
            "SELECT bet_id, status FROM my_bets WHERE status NOT IN ('won','lost','void','cashed_out','pending')",
        "Legs whose bet_id is not in my_bets.csv":
            "SELECT l.bet_id, l.leg_no FROM my_legs l LEFT JOIN my_bets b USING (bet_id) WHERE b.bet_id IS NULL",
        "Legs with a result other than won / lost / void / pending":
            "SELECT bet_id, leg_no, result FROM my_legs WHERE result NOT IN ('won','lost','void','pending')",
        "Legs with odds typed but unreadable":
            "SELECT bet_id, leg_no, leg_odds_text FROM my_legs WHERE leg_odds IS NULL AND leg_odds_text IS NOT NULL AND trim(leg_odds_text) <> ''",
        "Bets where num_legs does not match the number of legs typed in":
            """SELECT b.bet_id, b.num_legs, COUNT(l.leg_no) AS legs_typed
               FROM my_bets b LEFT JOIN my_legs l USING (bet_id)
               GROUP BY b.bet_id, b.num_legs HAVING b.num_legs <> COUNT(l.leg_no)""",
        "Duplicate bet_ids":
            "SELECT bet_id, COUNT(*) AS n FROM my_bets GROUP BY bet_id HAVING COUNT(*) > 1",
    }
    problems = 0
    for label, sql in checks.items():
        if con.execute(sql).fetchall():
            problems += 1
            print(f"\n[FIX] {label}:")
            con.sql(sql).show()
    return problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--example", action="store_true", help="load the made-up example bets")
    args = parser.parse_args()

    prefix = "example" if args.example else "my"
    bets_file = BETS_DIR / f"{prefix}_bets.csv"
    legs_file = BETS_DIR / f"{prefix}_legs.csv"

    DB_PATH.parent.mkdir(exist_ok=True)
    con = duckdb.connect(str(DB_PATH))
    load(con, bets_file.as_posix(), legs_file.as_posix())

    n_bets = con.execute("SELECT COUNT(*) FROM my_bets").fetchall()[0][0]
    n_legs = con.execute("SELECT COUNT(*) FROM my_legs").fetchall()[0][0]
    print(f"Loaded {n_bets} bets and {n_legs} legs from {bets_file.name} and {legs_file.name}")

    problems = check(con)
    print("\nAll checks passed." if problems == 0 else f"\n{problems} check(s) need fixing in the CSVs, then run this again.")

    gate = 30
    status = "PASSED" if n_bets >= gate and problems == 0 else "not yet"
    print(f"Phase 1 gate: {n_bets} of {gate} bets logged -> {status}")
    con.close()
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
