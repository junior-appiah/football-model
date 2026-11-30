"""Phase 2: link your bet legs to matches in the database, and fill in the league.

Paddy Power and football-data spell teams differently ("Man Utd" v "Man United",
"Nottm Forest" v "Nott'm Forest"). For each leg we only look at matches played that
day (or a day either side), then pick the one whose home AND away names are most alike.
Because only a handful of games are played on any one day, this is very reliable.

If a pair is matched wrongly or missed, add a line to data/team_aliases.csv:
  bookie_name,football_data_name
  Paris St-G,Paris SG

Run AFTER load_bets.py and load_matches.py:
  python src/link_bets.py
"""
import csv
import difflib
import re
import unicodedata
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "db" / "football.duckdb"
ALIASES = ROOT / "data" / "team_aliases.csv"

WORD_SWAPS = {"utd": "united", "man": "manchester", "nottm": "nottingham", "sheff": "sheffield",
              "st": "saint", "ath": "athletic", "co": "county", "rvs": "rovers"}
DROP_WORDS = {"fc", "afc", "cf", "sc", "the"}


def norm(name):
    """Lower-case, strip accents and punctuation, expand common short forms."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s.replace("'", ""))
    words = [WORD_SWAPS.get(w, w) for w in s.split() if w not in DROP_WORDS]
    return " ".join(words)


def similarity(a, b):
    a, b = norm(a), norm(b)
    if a == b:
        return 1.0
    if a and b and (a in b or b in a):
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


def load_aliases():
    if not ALIASES.exists():
        ALIASES.write_text("bookie_name,football_data_name\n", encoding="utf-8")
        return {}
    with open(ALIASES, newline="", encoding="utf-8") as f:
        return {r["bookie_name"].strip(): r["football_data_name"].strip() for r in csv.DictReader(f)}


def main():
    con = duckdb.connect(str(DB_PATH))
    aliases = load_aliases()
    legs = con.execute("""
        SELECT DISTINCT match_date, home_team, away_team FROM my_legs
        WHERE match_date IS NOT NULL AND home_team IS NOT NULL
    """).fetchall()
    matches = con.execute("""
        SELECT m.match_id, m.match_date, m.home_team, m.away_team, m.div, l.league_name
        FROM matches m JOIN leagues l USING (div)
    """).fetchall()
    by_date = {}
    for row in matches:
        by_date.setdefault(row[1], []).append(row)

    links = []
    for date, home, away in legs:
        h, a = aliases.get(home, home), aliases.get(away, away)
        candidates = []
        for shift in (0, -1, 1):
            d = date.fromordinal(date.toordinal() + shift)
            candidates += by_date.get(d, [])
        best, best_score = None, 0.0
        for mid, _, mh, ma, div, league in candidates:
            score = min(similarity(h, mh), similarity(a, ma))
            if score > best_score:
                best, best_score = (mid, div, league, mh, ma), score
        if best and best_score >= 0.6:
            links.append((date, home, away, best[0], best[1], best[2], round(best_score, 2), f"{best[3]} v {best[4]}"))

    con.execute("""CREATE OR REPLACE TABLE leg_match_links (
        match_date DATE, home_team VARCHAR, away_team VARCHAR, match_id VARCHAR,
        div VARCHAR, league_name VARCHAR, score DOUBLE, matched_as VARCHAR)""")
    if links:
        con.executemany("INSERT INTO leg_match_links VALUES (?, ?, ?, ?, ?, ?, ?, ?)", links)
    con.execute("""
        UPDATE my_legs SET league = k.league_name
        FROM leg_match_links k
        WHERE my_legs.match_date = k.match_date AND my_legs.home_team = k.home_team
          AND my_legs.away_team = k.away_team
    """)

    games = len(legs)
    print(f"Linked {len(links)} of your {games} different games to a match in the database.")
    print(f"The other {games - len(links)} are in competitions the model does not cover yet "
          "(cups, European games, internationals, other countries), or a name needs an alias.\n")
    print("Linked games where the names were not an exact match (check these look right):")
    con.sql("""
        SELECT match_date, home_team || ' v ' || away_team AS your_slip, matched_as, league_name, score
        FROM leg_match_links WHERE score < 1 ORDER BY score
    """).show(max_width=200)
    print("Your legs by league now:")
    con.sql("""
        SELECT COALESCE(league, 'not in model leagues') AS league, COUNT(*) AS legs,
               ROUND(AVG((result = 'won')::INT), 3) AS hit_rate
        FROM my_legs WHERE result IN ('won', 'lost')
        GROUP BY ALL ORDER BY legs DESC
    """).show()
    con.close()


if __name__ == "__main__":
    main()
