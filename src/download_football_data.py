"""Phase 2: download match data (results, stats, odds) from football-data.co.uk.

Every file lives at  https://www.football-data.co.uk/mmz4281/<season>/<division>.csv
  season   = two-digit start year + two-digit end year, e.g. 2526 for 2025/26
  division = E0 Premier League, E1 Championship, E2 League One, E3 League Two,
             SP1 La Liga, D1 Bundesliga, I1 Serie A, F1 Ligue 1

Files are saved as data/raw/football-data/<season>/<division>.csv so seasons never overwrite each other.
Files you already have are skipped, so it is safe to run again.

Run from the project folder (with (.venv) switched on):
  python src/download_football_data.py
  python src/download_football_data.py --first 2005     (go further back, from 2005/06)
  python src/download_football_data.py --refresh-current (re-download this season's files to get the latest games)
"""
import argparse
import datetime
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "raw" / "football-data"
BASE = "https://www.football-data.co.uk/mmz4281/{season}/{div}.csv"

# Codes from football-data.co.uk. Wave 1 = the plan's first leagues; the rest are free extras
# in the same file format (Wave 2 = second tiers + National League, Wave 4 = other European leagues).
LEAGUES = {
    "E0": "England Premier League", "E1": "England Championship",
    "E2": "England League One", "E3": "England League Two",
    "SP1": "Spain La Liga", "D1": "Germany Bundesliga", "I1": "Italy Serie A", "F1": "France Ligue 1",
    "EC": "England National League", "SP2": "Spain Segunda", "D2": "Germany 2. Bundesliga",
    "I2": "Italy Serie B", "F2": "France Ligue 2",
    "N1": "Netherlands Eredivisie", "B1": "Belgium Pro League", "P1": "Portugal Liga",
    "T1": "Turkey Super Lig", "G1": "Greece Super League",
    "SC0": "Scotland Premiership", "SC1": "Scotland Championship",
}


def season_code(start_year):
    return f"{start_year % 100:02d}{(start_year + 1) % 100:02d}"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--first", type=int, default=2015, help="first season start year (default 2015 = 2015/16)")
    today = datetime.date.today()
    current = today.year if today.month >= 7 else today.year - 1   # seasons start in July/August
    p.add_argument("--last", type=int, default=current, help="last season start year (default: the current season)")
    p.add_argument("--refresh-current", action="store_true", help="re-download the latest season")
    args = p.parse_args()

    got, skipped, failed = 0, 0, []
    for year in range(args.first, args.last + 1):
        season = season_code(year)
        for div, name in LEAGUES.items():
            target = OUT / season / f"{div}.csv"
            is_current = year == args.last
            if target.exists() and not (is_current and args.refresh_current):
                skipped += 1
                continue
            url = BASE.format(season=season, div=div)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (personal football model)"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read()
                if len(data) < 500:
                    raise ValueError(f"file too small ({len(data)} bytes)")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                got += 1
                print(f"  OK   {season} {div:<4} {name}  ({len(data) // 1024} KB)")
            except (urllib.error.URLError, ValueError, TimeoutError) as e:
                failed.append((season, div, str(e)))
                print(f"  FAIL {season} {div:<4} {name}  -> {e}")
            time.sleep(1)  # be polite to a free website

    # Upcoming fixtures (all leagues in one file) for the fair-price sheet. Always refreshed.
    fx_url = "https://www.football-data.co.uk/fixtures.csv"
    try:
        req = urllib.request.Request(fx_url, headers={"User-Agent": "Mozilla/5.0 (personal football model)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        (ROOT / "data" / "raw").mkdir(parents=True, exist_ok=True)
        (ROOT / "data" / "raw" / "fixtures.csv").write_bytes(data)
        print(f"  OK   upcoming fixtures  ({len(data) // 1024} KB)")
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"  FAIL upcoming fixtures -> {e}")

    print(f"\nDownloaded {got}, already had {skipped}, failed {len(failed)}.")
    total = len(list(OUT.glob("*/*.csv")))
    print(f"You now have {total} files in data/raw/football-data/")
    if failed:
        print("Send Claude the FAIL lines above.")


if __name__ == "__main__":
    main()
