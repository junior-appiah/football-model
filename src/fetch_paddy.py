"""Fetch Paddy Power's prices automatically (OddsPapi free API) so you never type them again.

  python src/fetch_paddy.py            fetch prices for the games in the price sheet
  python src/fetch_paddy.py leagues    (re)build the league list and show what matched
  python src/fetch_paddy.py offline    re-run on the last saved reply (0 requests; for fixing matching)
  python src/fetch_paddy.py closing    re-price your open Paddy picks just before kick-off (closing check)
  python src/fetch_paddy.py fixtures   next 8 days' games for all 20 leagues -> data/raw/fixtures_oddspapi.csv
                                       (so you don't wait for football-data's weekly fixtures list)

What it does:
  1. Reads your key from data/oddspapi_key.txt (one line, nothing else).
  2. Finds OddsPapi's id for each of our 20 leagues (saved to data/oddspapi/league_map.csv, done once).
  3. Asks for Paddy Power's prices in those leagues (about 4-5 requests per run; free plan = 250/month).
  4. Matches each game to the price sheet (same day +/- 1, similar team names).
  5. Writes data/paddy_prices_auto.txt in the same format you typed by hand.
     paper_trade.py add reads it together with data/paddy_prices.txt (typed prices win if both exist).
  6. Any Paddy market it couldn't map onto the sheet goes to data/oddspapi/unmapped_markets.csv,
     so we can add it next time.

Every number here comes from Paddy's live prices at the moment you run it. Prices move, so run it
close to when you'd bet (Friday night or Saturday morning).
"""
import csv
import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

import difflib
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
KEY_FILE = ROOT / "data" / "oddspapi_key.txt"
CACHE = ROOT / "data" / "oddspapi"
LEAGUE_MAP = CACHE / "league_map.csv"
SHEET = ROOT / "data" / "output" / "price_sheet.csv"
OUT = ROOT / "data" / "paddy_prices_auto.txt"
UNMAPPED = CACHE / "unmapped_markets.csv"
BASE = "https://api.oddspapi.io/v4"
BOOKMAKER = "paddypower"
SOCCER = 10
CHUNK = 5            # league ids per odds request (assumption: keeps each reply a sensible size)
COOLDOWN = 1.1       # seconds between requests (docs: 0.5-1s cooldown per endpoint)

# Our league -> (country slug words, accepted OddsPapi tournament names). Names compared after norm().
LEAGUES = {
    "Premier League":        ("england", ["premier league"]),
    "Championship":          ("england", ["championship"]),
    "League One":            ("england", ["league one", "league 1"]),
    "League Two":            ("england", ["league two", "league 2"]),
    "National League":       ("england", ["national league"]),
    "La Liga":               ("spain", ["laliga", "la liga", "primera division"]),
    "Segunda Division":      ("spain", ["laliga 2", "la liga 2", "laliga hypermotion", "segunda division"]),
    "Bundesliga":            ("germany", ["bundesliga"]),
    "2. Bundesliga":         ("germany", ["2 bundesliga", "2nd bundesliga"]),
    "Serie A":               ("italy", ["serie a"]),
    "Serie B":               ("italy", ["serie b"]),
    "Ligue 1":               ("france", ["ligue 1"]),
    "Ligue 2":               ("france", ["ligue 2"]),
    "Eredivisie":            ("netherlands", ["eredivisie"]),
    "Belgian Pro League":    ("belgium", ["pro league", "first division a", "jupiler pro league"]),
    "Liga Portugal":         ("portugal", ["liga portugal", "primeira liga", "liga portugal betclic"]),
    "Turkish Super Lig":     ("turkey|turkiye", ["super lig", "superlig", "trendyol super lig", "turkiye super lig"]),
    "Greek Super League":    ("greece", ["super league", "super league 1"]),
    "Scottish Premiership":  ("scotland", ["premiership"]),
    "Scottish Championship": ("scotland", ["championship"]),
}

requests_used = 0


# ---------------------------------------------------------------- team-name matching (self-contained)
ALIASES = ROOT / "data" / "team_aliases.csv"
WORD_SWAPS = {"utd": "united", "man": "manchester", "nottm": "nottingham", "sheff": "sheffield",
              "st": "saint", "ath": "athletic", "co": "county", "rvs": "rovers", "weds": "wednesday"}
DROP_WORDS = {"fc", "afc", "cf", "sc", "the"}


def norm(name):
    """Lower-case, strip accents and punctuation, expand common short forms."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s.replace("'", ""))
    return " ".join(WORD_SWAPS.get(w, w) for w in s.split() if w not in DROP_WORDS)


def similarity(a, b):
    a, b = norm(a), norm(b)
    if a == b:
        return 1.0
    if a and b and (a in b or b in a):
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


# OddsPapi name -> football-data name, for names too different to match by spelling.
# The ones marked (guess) are my best guess at football-data's spelling; harmless if wrong.
BUILT_IN_ALIASES = {
    "Queens Park Rangers": "QPR", "1 FC Nuremberg": "Nurnberg", "Borussia Monchengladbach": "M'gladbach",
    "Inter Milano": "Inter", "AC Milan": "Milan", "RC Deportivo de A Coruna": "La Coruna",
    "Sporting Gijon": "Sp Gijon", "Real Sociedad San Sebastian B": "Sociedad B", "Atletico Madrid": "Ath Madrid",
    "Athletic Bilbao": "Ath Bilbao", "Eintracht Frankfurt": "Ein Frankfurt", "Nottingham Forest": "Nott'm Forest",
    "Manchester United": "Man United", "Manchester City": "Man City", "Sheffield Wednesday": "Sheffield Weds",
    "RC Celta Fortuna": "Celta B",                       # (guess)
    "Amed Sportif Faaliyetler": "Amed",                  # (guess)
    "POT Iraklis": "Iraklis", "Panaitolikos Agrinio": "Panetolikos",   # (guess)
    # added 28 Nov 2026 from the 'no clear match' list (football-data's usual spellings)
    "Sporting CP": "Sp Lisbon", "FC Porto": "Porto", "1. FC Cologne": "FC Koln", "FC Augsburg": "Augsburg",
    "Istanbul Basaksehir": "Basaksehir", "Olympiacos Piraeus": "Olympiakos", "Aris Thessaloniki": "Aris",
    "Heart of Midlothian FC": "Hearts", "Aberdeen FC": "Aberdeen", "Borussia Dortmund": "Dortmund",
    "Schalke 04": "Schalke 04", "SV 07 Elversberg": "Elversberg", "VfB Stuttgart": "Stuttgart",
    "Real Betis Seville": "Betis", "CA Osasuna": "Osasuna", "Elche CF": "Elche", "Getafe CF": "Getafe",
    "Valencia CF": "Valencia",
}


def load_aliases():
    """Built-in list plus optional data/team_aliases.csv (columns bookie_name,football_data_name)."""
    out = dict(BUILT_IN_ALIASES)
    if ALIASES.exists():
        try:
            with open(ALIASES, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if r.get("bookie_name") and r.get("football_data_name"):
                        out[r["bookie_name"].strip()] = r["football_data_name"].strip()
        except (KeyError, csv.Error):
            pass
    return out


# ---------------------------------------------------------------- talking to the API
def api_key():
    if not KEY_FILE.exists() or not KEY_FILE.read_text().strip():
        print("No OddsPapi key yet.\n"
              "  1. Sign up free at https://oddspapi.io and copy your API key from your account page.\n"
              "  2. Make the file data/oddspapi_key.txt and paste the key in it (one line, nothing else).\n"
              "  3. Run this again.")
        sys.exit(0)
    return KEY_FILE.read_text().strip()


def get(path, **params):
    global requests_used
    params["apiKey"] = api_key()
    for attempt in range(3):
        time.sleep(COOLDOWN)
        r = requests.get(f"{BASE}/{path}", params=params, timeout=60)
        requests_used += 1
        if r.status_code == 429:          # too fast: wait and try again
            time.sleep(3 * (attempt + 1))
            continue
        if r.status_code in (401, 403):
            print(f"OddsPapi said the key isn't accepted ({r.status_code}): {r.text[:300]}\n"
                  "Check data/oddspapi_key.txt has exactly the key, with no spaces or quotes.")
            sys.exit(1)
        if r.status_code != 200:
            print(f"OddsPapi error {r.status_code} on {path}: {r.text[:300]}")
            sys.exit(1)
        return r.json()
    print("OddsPapi kept saying 'too many requests'. Wait a minute and run again.")
    sys.exit(1)


def cached(name, path, max_age_days, **params):
    """Save slow-changing lists (leagues, markets) so they don't eat the monthly allowance."""
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / name
    if f.exists() and datetime.now() - datetime.fromtimestamp(f.stat().st_mtime) < timedelta(days=max_age_days):
        return json.loads(f.read_text(encoding="utf-8"))
    data = get(path, **params)
    f.write_text(json.dumps(data), encoding="utf-8")
    return data


def as_list(data):
    if isinstance(data, dict):
        for k in ("data", "results", "items"):
            if isinstance(data.get(k), list):
                return data[k]
    return data if isinstance(data, list) else []


# ---------------------------------------------------------------- step 2: league ids
def build_league_map(force=False):
    if LEAGUE_MAP.exists() and not force:
        with open(LEAGUE_MAP, newline="", encoding="utf-8") as f:
            return {r["league"]: r["tournament_id"] for r in csv.DictReader(f) if r["tournament_id"].strip()}
    tours = as_list(cached("tournaments.json", "tournaments", 30 if not force else 0, sportId=SOCCER))
    rows, found = [], {}
    for league, (country, names) in LEAGUES.items():
        want = {norm(n) for n in names}
        hits = [t for t in tours
                if any(c in norm(str(t.get("categorySlug", "")) + " " + str(t.get("categoryName", "")))
                       for c in country.split("|"))
                and norm(str(t.get("tournamentName", ""))) in want]
        # if two look right (e.g. a women's league with the same name), prefer the one with more fixtures
        hits.sort(key=lambda t: -(t.get("futureFixtures") or t.get("upcomingFixtures") or 0))
        t = hits[0] if hits else None
        rows.append({"league": league, "tournament_id": t["tournamentId"] if t else "",
                     "oddspapi_name": f'{t.get("categoryName", t.get("categorySlug"))} / {t["tournamentName"]}' if t else "NOT FOUND"})
        if t:
            found[league] = str(t["tournamentId"])
    with open(LEAGUE_MAP, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["league", "tournament_id", "oddspapi_name"])
        w.writeheader()
        w.writerows(rows)
    print("League matching (saved to data/oddspapi/league_map.csv; fix any wrong id by hand):")
    for r in rows:
        print(f"  {r['league']:<23} -> {r['oddspapi_name']}  (id {r['tournament_id'] or '-'})")
    missing = [r["league"] for r in rows if not r["tournament_id"]]
    if missing:
        print("\nNot found: " + ", ".join(missing) + ". Open data/oddspapi/tournaments.json, search for the "
              "league and paste its tournamentId into league_map.csv.")
    return found


# ---------------------------------------------------------------- step 3/6: turn a Paddy market into a sheet line
STAT_WORDS = [("corner", "corners"), ("card", "cards"), ("booking", "cards"), ("shots on target", "shots on target"),
              ("save", "saves")]


def market_info():
    """marketId -> dict(name, type, handicap, period, playerProp, outcomes{outcomeId: outcomeName})."""
    info = {}
    for m in as_list(cached("markets.json", "markets", 30)):
        if m.get("sportId", SOCCER) != SOCCER:
            continue
        info[str(m["marketId"])] = dict(name=str(m.get("marketName", "")), type=str(m.get("marketType", "")),
                                        handicap=m.get("handicap"), period=str(m.get("period", "")),
                                        prop=bool(m.get("playerProp")),
                                        outcomes={str(o["outcomeId"]): str(o["outcomeName"]) for o in m.get("outcomes", [])})
    return info


def to_line(m, outcome, home, away):
    """Return the text we'd have typed (e.g. 'corners over 9.5'), or None if the sheet has no such line.
    Mapped by OddsPapi's marketType, as seen in Paddy's real reply (market_dump.txt, 21 Nov 2026).
    team1 = home team, team2 = away team."""
    typ, per, o = m["type"].lower(), m["period"].lower(), outcome.strip().lower()
    if m["prop"] or typ.startswith("players"):
        return None
    full, first = per == "fulltime", per == "p1"
    side = "over" if o.startswith("over") else "under" if o.startswith("under") else None
    line = m["handicap"]
    half_line = line is not None and abs(float(line) % 1 - 0.5) < 1e-9
    ln = f"{float(line):g}" if line is not None else ""
    team = home if typ.endswith("team1") else away if typ.endswith("team2") else None

    if typ == "1x2" and full:
        return {"1": home, "x": "draw", "2": away}.get(o)
    if typ == "bothteamsscore" and full and o in ("yes", "no"):
        return f"btts {o}"
    if typ == "correctscore" and full:
        sc = re.fullmatch(r"(\d+)\s*[:\-]\s*(\d+)", o)
        return f"score {sc.group(1)}-{sc.group(2)}" if sc else None
    if typ == "totals" and side and half_line:
        if full:
            return f"{side} {ln}"
        if first:
            return f"first half {side} {ln}"
        return None
    for stat in ("corners", "cards"):           # cards types are a guess (Paddy showed none on 21 Nov)
        if not full:
            continue
        if typ == f"totals-{stat}" and side and half_line:
            return f"{stat} {side} {ln}"
        if typ in (f"teamtotals-{stat}-team1", f"teamtotals-{stat}-team2") and side and half_line:
            return f"{stat} {team} {side} {ln}"
        if typ == f"1x2-{stat}":
            pick = {"1": f"{home} most", "x": "tie", "2": f"{away} most"}.get(o)
            return f"{stat} {pick}" if pick else None
    return None   # team goal totals, handicaps, first-half corners, players etc.: not on the sheet yet


# ---------------------------------------------------------------- step 4: games
def sheet_games():
    if not SHEET.exists():
        print("No price sheet yet. Run first: python src/team_model.py sheet")
        sys.exit(1)
    sh = pd.read_csv(SHEET, dtype={"date": str})
    g = sh[["date", "league", "match"]].drop_duplicates().copy()
    g["day"] = pd.to_datetime(g["date"], dayfirst=("/" in str(g["date"].iloc[0]))).dt.date
    g[["home", "away"]] = g["match"].str.split(" v ", n=1, expand=True)
    return g


def team_names(fixtures):
    """OddsPapi gives team ids only; fetch the participants list once (cached 14 days) and turn ids into names."""
    f0 = fixtures[0] if fixtures else {}
    if "participant1Name" in f0:
        return None
    raw = cached("participants.json", "participants", 14, sportId=SOCCER)
    names = {}

    def add(pid, p):
        if isinstance(p, str):
            names[str(pid)] = p
        elif isinstance(p, dict):
            n = next((p[k] for k in ("participantName", "name", "shortName", "participantNameShort", "slug",
                                     "participantSlug") if p.get(k)), None)
            i = next((p[k] for k in ("participantId", "id") if p.get(k) is not None), pid)
            if n and i is not None:
                names[str(i)] = n

    if isinstance(raw, dict) and not as_list(raw):
        for k, v in raw.items():
            add(k, v)
    for p in as_list(raw):
        add(None, p)
    if not names:
        print("Couldn't read team names from OddsPapi's participants list. Start of it (send to Claude):")
        print("  " + json.dumps(raw)[:600])
    return names


def fixture_teams(fx, names):
    if names is None:
        return fx.get("participant1Name"), fx.get("participant2Name")
    if "participants" in fx and isinstance(fx["participants"], dict):
        p = fx["participants"]
        return p.get("home", {}).get("name"), p.get("away", {}).get("name")
    return names.get(str(fx.get("participant1Id"))), names.get(str(fx.get("participant2Id")))



def kickoff(fx):
    """startTime may be text ('2026-11-21T15:00:00Z') or a number (seconds or milliseconds since 1970)."""
    v = fx.get("startTime", fx.get("startDate", fx.get("start_time")))
    if v is None:
        return None
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
        v = float(v)
        t = pd.to_datetime(v, unit="ms" if v > 1e11 else "s", utc=True)
    else:
        t = pd.to_datetime(v, utc=True, errors="coerce")
    return None if pd.isna(t) else t


OFFLINE = False


# ---------------------------------------------------------------- fixtures straight from OddsPapi
REUSE_MINUTES = 30
FIXTURES_OUT = ROOT / "data" / "raw" / "fixtures_oddspapi.csv"
DB_PATH = ROOT / "db" / "football.duckdb"
def paddy_price(fx, market_name_test, outcome):
    """Paddy's price for one outcome of the full-time result or over/under 2.5 (None if missing)."""
    book = (fx.get("bookmakerOdds") or {}).get(BOOKMAKER) or {}
    for mid, mk in (book.get("markets") or {}).items():
        m = MINFO.get(str(mid))
        if not m or not market_name_test(m):
            continue
        for oid, oc in (mk.get("outcomes") or {}).items():
            if m["outcomes"].get(str(oid), "").strip().lower() == outcome:
                for pl in (oc.get("players") or {}).values():
                    if pl.get("price") and pl["price"] > 1:
                        return pl["price"]
    return None


MINFO = {}


def fixtures():
    """Write next games for all 20 leagues to data/raw/fixtures_oddspapi.csv in football-data's layout,
    so the price sheet doesn't have to wait for football-data's weekly fixtures list."""
    import duckdb
    global MINFO
    lmap = build_league_map()
    MINFO = market_info()
    con = duckdb.connect(str(DB_PATH), read_only=True)
    leagues = con.execute("SELECT div, league_name FROM leagues").df()
    season = con.execute("SELECT MAX(season) FROM matches").fetchone()[0]
    teams = con.execute(f"""SELECT DISTINCT div, home_team AS team FROM matches WHERE season = '{season}'
                            UNION SELECT DISTINCT div, away_team FROM matches WHERE season = '{season}'""").df()
    con.close()
    div_of = dict(zip(leagues["league_name"], leagues["div"]))
    ids = [lmap[l] for l in LEAGUES if l in lmap and l in div_of]
    id_to_league = {lmap[l]: l for l in LEAGUES if l in lmap}
    allf = []
    for i in range(0, len(ids), CHUNK):
        allf += as_list(get("odds-by-tournaments", bookmaker=BOOKMAKER, tournamentIds=",".join(ids[i:i + CHUNK]),
                            oddsFormat="decimal"))
    CACHE.mkdir(parents=True, exist_ok=True)
    (CACHE / "last_paddy_reply.json").write_text(json.dumps(allf), encoding="utf-8")
    names = team_names(allf)
    aliases = load_aliases()
    rows, misses = [], []
    now = pd.Timestamp.now(tz="UTC")
    for fx in allf:
        h, a = fixture_teams(fx, names)
        start = kickoff(fx)
        league = id_to_league.get(str(fx.get("tournamentId")))
        if not (h and a and start is not None and league) or start < now or start > now + pd.Timedelta(days=8):
            continue
        div = div_of[league]
        pool = list(teams.loc[teams["div"] == div, "team"])

        def best(n):
            n = aliases.get(n, n)
            if n in pool:
                return n, 1.0
            words = set(norm(n).split())
            sc = sorted(((similarity(n, t), len(words & set(norm(t).split())), t) for t in pool), reverse=True)
            if not sc or sc[0][0] < 0.75 or (len(sc) > 1 and sc[1][:2] == sc[0][:2]):
                return None, sc[0][0] if sc else 0
            return sc[0][2], sc[0][0]

        hh, _ = best(h)
        aa, _ = best(a)
        if not hh or not aa:
            misses.append(f"{league}: {h} v {a}  ->  {hh or '??'} v {aa or '??'}")
            continue
        is_1x2 = lambda m: m["type"].lower() == "1x2" and m["period"].lower() == "fulltime"
        is_ou25 = lambda m: m["type"].lower() == "totals" and m["period"].lower() == "fulltime" \
            and m["handicap"] is not None and float(m["handicap"]) == 2.5
        local = start.tz_convert("Europe/London")
        rows.append({"Div": div, "Date": local.strftime("%d/%m/%Y"), "Time": local.strftime("%H:%M"),
                     "HomeTeam": hh, "AwayTeam": aa,
                     "AvgH": paddy_price(fx, is_1x2, "1"), "AvgD": paddy_price(fx, is_1x2, "x"),
                     "AvgA": paddy_price(fx, is_1x2, "2"),
                     "Avg>2.5": paddy_price(fx, is_ou25, "over"), "Avg<2.5": paddy_price(fx, is_ou25, "under")})
    out = pd.DataFrame(rows).drop_duplicates(["Div", "HomeTeam", "AwayTeam"])
    FIXTURES_OUT.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(FIXTURES_OUT, index=False)
    print(f"\nNext 8 days from OddsPapi: {len(out)} games in your leagues -> data/raw/fixtures_oddspapi.csv")
    if len(out):
        print(out.groupby("Div").size().rename("games").to_string())
        print(f"Dates: {out['Date'].min()} .. {out['Date'].max()}   (Paddy's own prices fill the market columns)")
    if misses:
        print(f"\n{len(misses)} games skipped: a team name didn't clearly match the database. First few:")
        for m in misses[:10]:
            print("  " + m)
        print("Fix: add 'OddsPapi name,database name' lines to data/team_aliases.csv")
    print(f"Requests used this run: {requests_used} (free plan: 250 a month)")


def dump_markets(team_word="Man City"):
    """Write every Paddy market for one game (from the saved reply, 0 requests) to a text file to check the mapping."""
    fixtures_ = json.loads((CACHE / "last_paddy_reply.json").read_text(encoding="utf-8"))
    minfo = market_info()
    names = team_names(fixtures_)
    out = []
    seen = {}
    for fx in fixtures_:
        h, a = fixture_teams(fx, names)
        book = (fx.get("bookmakerOdds") or {}).get(BOOKMAKER) or {}
        for mid, mk in (book.get("markets") or {}).items():
            m = minfo.get(str(mid), {})
            seen.setdefault(str(mid), m)
        if not (h and a) or norm(team_word) not in norm(h + " " + a):
            continue
        out.append(f"GAME: {h} v {a}  ({fx.get('startTime')})")
        for mid, mk in sorted((book.get("markets") or {}).items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
            m = minfo.get(str(mid), {})
            prices = []
            for oid, oc in (mk.get("outcomes") or {}).items():
                for pl in (oc.get("players") or {}).values():
                    prices.append(f'{m.get("outcomes", {}).get(str(oid), oid)}'
                                  f'{"/" + str(pl.get("playerName")) if pl.get("playerName") else ""}='
                                  f'{pl.get("price")} [{pl.get("bookmakerOutcomeId")}]')
            out.append(f'  id {mid} | {m.get("name")} | type {m.get("type")} | period {m.get("period")} | '
                       f'line {m.get("handicap")} | maps to: '
                       f'{[to_line(m, m.get("outcomes", {}).get(str(o), ""), "HOME", "AWAY") for o in (mk.get("outcomes") or {})] if m else "-"}')
            out.append("      " + "; ".join(prices[:12]))
        break
    out.append("\nALL MARKET TYPES PADDY OFFERS (id | name | type | period | line):")
    for mid, m in sorted(seen.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0):
        out.append(f'  {mid} | {m.get("name")} | {m.get("type")} | {m.get("period")} | {m.get("handicap")}')
    f = CACHE / "market_dump.txt"
    f.write_text("\n".join(out), encoding="utf-8")
    print(f"Wrote data/oddspapi/market_dump.txt ({len(out)} lines, 0 requests). Send that file to Claude.")


def paddy_lines(fx, minfo, home, away, unmapped=None):
    """All of Paddy's prices for one game, as sheet-style text lines: {'corners over 9.5': 1.6, ...}."""
    book = (fx.get("bookmakerOdds") or {}).get(BOOKMAKER) or {}
    lines, clashes = {}, set()
    for mid, mk in (book.get("markets") or {}).items():
        m = minfo.get(str(mid))
        for oid, oc in (mk.get("outcomes") or {}).items():
            for pl in (oc.get("players") or {}).values():
                price = pl.get("price")
                if not price or price <= 1 or pl.get("active") is False:
                    continue
                oname = (m or {}).get("outcomes", {}).get(str(oid), pl.get("bookmakerOutcomeId", str(oid)))
                text = to_line(m, oname, home, away) if m else None
                if text:
                    if text in lines and abs(lines[text] - price) > 1e-9:
                        clashes.add(text)          # two markets claim the same line: trust neither
                    lines[text] = price
                elif unmapped is not None:
                    key = (str(mid), (m or {}).get("name", "?"), (m or {}).get("period", "?"), (m or {}).get("handicap"))
                    unmapped[key] = unmapped.get(key, 0) + 1
    for t in clashes:
        lines.pop(t, None)
    return lines


# ---------------------------------------------------------------- pre-kick-off prices (closing check)
CLOSING_FILE = ROOT / "data" / "paddy_closing.csv"


def closing():
    """Fetch Paddy's prices again shortly before kick-off and store them next to each open Paddy pick.
    Run it an hour or so before the games you care about (e.g. Sat 14:00 for the 15:00s). The latest
    price fetched BEFORE kick-off is kept, so running it more than once a day is fine."""
    import paper_trade as pt
    log = pt.load_log()
    today = datetime.now().strftime("%Y-%m-%d")
    open_ = log[(log["result"] == "open") & (log["bookie"] == "Paddy") & (log["date"] >= today)]
    if open_.empty:
        print("No open Paddy picks for today or later. Nothing to check.")
        return
    lmap = build_league_map()
    leagues = sorted(set(open_["league"]) & set(lmap))
    ids = [lmap[l] for l in leagues]
    id_to_league = {lmap[l]: l for l in leagues}
    minfo = market_info()
    aliases = load_aliases()
    fixtures_ = []
    for i in range(0, len(ids), CHUNK):
        fixtures_ += as_list(get("odds-by-tournaments", bookmaker=BOOKMAKER, tournamentIds=",".join(ids[i:i + CHUNK]),
                                 oddsFormat="decimal"))
    names = team_names(fixtures_)
    now = pd.Timestamp.now(tz="UTC")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    games = open_[["date", "league", "match"]].drop_duplicates()
    games = games.assign(day=pd.to_datetime(games["date"]).dt.date)
    rows_out, n_games, started = [], 0, 0
    for fx in fixtures_:
        h, a = fixture_teams(fx, names)
        start = kickoff(fx)
        league = id_to_league.get(str(fx.get("tournamentId")))
        if not (h and a and start is not None and league):
            continue
        if start <= now:
            started += 1                      # already kicked off: keep the earlier pre-match price
            continue
        day = start.tz_convert("Europe/London").date()
        cand = games[(games["league"] == league) & games["day"].between(day - timedelta(days=1), day + timedelta(days=1))]
        if cand.empty:
            continue
        h2, a2 = aliases.get(h, h), aliases.get(a, a)
        sc = cand.apply(lambda r: min(similarity(h2, r["match"].split(" v ", 1)[0]),
                                      similarity(a2, r["match"].split(" v ", 1)[1])), axis=1)
        if sc.max() < 0.6:
            continue
        match = cand.loc[sc.idxmax(), "match"]
        home, away = match.split(" v ", 1)
        picks_here = open_[open_["match"] == match]
        lines = paddy_lines(fx, minfo, home, away)
        n_games += 1
        for text, price in lines.items():
            idx = pt.find_row(picks_here, text)
            if idx is not None:
                r = picks_here.loc[idx]
                rows_out.append({"date": r["date"], "match": match, "market": r["market"], "selection": r["selection"],
                                 "bookie": "Paddy", "paddy_close": price, "kickoff": str(start), "fetched_at": stamp})
    new = pd.DataFrame(rows_out)
    key = ["date", "match", "market", "selection", "bookie"]
    if CLOSING_FILE.exists():
        old = pd.read_csv(CLOSING_FILE, dtype={"date": str})
        new = pd.concat([old, new], ignore_index=True)
    if not new.empty:
        new = new.drop_duplicates(key, keep="last")     # latest pre-kick-off fetch wins
        new.to_csv(CLOSING_FILE, index=False)
    got = len(rows_out)
    print(f"Pre-kick-off Paddy prices: {n_games} games still to start, {got} of your open Paddy picks re-priced "
          f"-> data/paddy_closing.csv  ({started} games already started were left alone)")
    if got:
        m = pd.DataFrame(rows_out).merge(open_[key + ["price"]], on=key, how="left")
        m["move"] = m["price"] / m["paddy_close"] - 1
        better, worse = int((m["move"] > 0.001).sum()), int((m["move"] < -0.001).sum())
        print(f"  Your logged price beats the price now on {better} picks, worse on {worse}, same on {got - better - worse}.")
        print("  (Beating the later price on most picks over time = the model is spotting real value.)")
    print(f"Requests used this run: {requests_used} (free plan: 250 a month)")

# ---------------------------------------------------------------- main run
def run():
    games = sheet_games()
    lmap = build_league_map()
    leagues_needed = sorted(set(games["league"]) & set(lmap))
    skipped = sorted(set(games["league"]) - set(lmap))
    if skipped:
        print("No OddsPapi id for: " + ", ".join(skipped) + " (see data/oddspapi/league_map.csv)")
    ids = [lmap[l] for l in leagues_needed]
    id_to_league = {lmap[l]: l for l in leagues_needed}
    minfo = market_info()
    aliases = load_aliases()

    reply = CACHE / "last_paddy_reply.json"
    fresh = reply.exists() and \
        datetime.now() - datetime.fromtimestamp(reply.stat().st_mtime) < timedelta(minutes=REUSE_MINUTES)
    return_offline = False
    if fresh and not OFFLINE:
        cached_ids = {str(f.get("tournamentId")) for f in json.loads(reply.read_text(encoding="utf-8"))}
        if set(ids) <= cached_ids:
            print(f"Re-using Paddy prices fetched in the last {REUSE_MINUTES} minutes (0 requests).")
            return_offline = True
    if OFFLINE or return_offline:
        if not reply.exists():
            print("No saved reply yet. Run: python src/fetch_paddy.py")
            sys.exit(1)
        fixtures = json.loads(reply.read_text(encoding="utf-8"))
        if OFFLINE:
            print(f"Offline: re-using the saved reply ({len(fixtures)} games), 0 requests.")
    else:
        fixtures = []
        for i in range(0, len(ids), CHUNK):
            part = as_list(get("odds-by-tournaments", bookmaker=BOOKMAKER, tournamentIds=",".join(ids[i:i + CHUNK]),
                               oddsFormat="decimal"))
            fixtures += part
        reply.write_text(json.dumps(fixtures), encoding="utf-8")
    names = team_names(fixtures)
    skipped = {"no team names": 0, "no kick-off time": 0, "league not on sheet": 0, "no sheet game that day": 0}

    out, unmapped, matched, unmatched_games = [], {}, 0, []
    for fx in fixtures:
        h, a = fixture_teams(fx, names)
        start = kickoff(fx)
        if not h or not a:
            skipped["no team names"] += 1
            continue
        if start is None:
            skipped["no kick-off time"] += 1
            continue
        day = start.tz_convert("Europe/London").date()
        league = id_to_league.get(str(fx.get("tournamentId")))
        if league is None:
            skipped["league not on sheet"] += 1
            continue
        h2, a2 = aliases.get(h, h), aliases.get(a, a)
        cand = games[(games["league"] == league) & games["day"].between(day - timedelta(days=1), day + timedelta(days=1))]
        if cand.empty:
            skipped["no sheet game that day"] += 1
            if len(unmatched_games) < 50:
                unmatched_games.append(f"{league}: {h} v {a} ({day}) - sheet has no {league} game that day")
            continue
        sc = cand.apply(lambda g: min(similarity(h2, g["home"]), similarity(a2, g["away"])), axis=1)
        if sc.max() < 0.6:
            unmatched_games.append(f"{league}: {h} v {a} ({day})")
            continue
        g = cand.loc[sc.idxmax()]
        lines = paddy_lines(fx, minfo, g["home"], g["away"], unmapped)
        if lines:
            matched += 1
            out.append(f"{g['match']}")
            out += [f"{t} = {p}" for t, p in lines.items()]
            out.append("")

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    OUT.write_text(f"# Fetched from OddsPapi (Paddy Power) at {stamp}. Made by fetch_paddy.py: don't edit, "
                   "it's overwritten each run.\n# Type your own prices in data/paddy_prices.txt instead.\n\n"
                   + "\n".join(out), encoding="utf-8")
    if unmapped:
        with open(UNMAPPED, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["market_id", "market_name", "period", "line", "prices_seen"])
            for k, n in sorted(unmapped.items(), key=lambda kv: -kv[1]):
                w.writerow([*k, n])

    n_prices = sum(1 for l in out if " = " in l)
    if fixtures and not matched:
        f0 = fixtures[0]
        print("\nDIAGNOSTICS (send this to Claude):")
        print("  skipped:", {k: v for k, v in skipped.items() if v})
        print("  first Paddy game fields:", sorted(f0.keys()))
        print("  first Paddy game:", {k: f0.get(k) for k in f0 if k not in ("bookmakerOdds",)})
        print("  teams read as:", fixture_teams(f0, names), " kick-off read as:", kickoff(f0))
        print("  sheet dates:", sorted(games["day"].astype(str).unique())[:6], " sheet leagues:",
              sorted(games["league"].unique())[:6])
    print(f"\nPaddy Power via OddsPapi: {len(fixtures)} games returned, {matched} matched to your sheet "
          f"({len(games)} games on it), {n_prices} prices -> data/paddy_prices_auto.txt")
    print(f"Requests used this run: {requests_used} (free plan: 250 a month)")
    if unmatched_games:
        print(f"\n{len(unmatched_games)} Paddy games had no clear match in the sheet (names too different?). First few:")
        for u in unmatched_games[:8]:
            print("  " + u)
        print("Fix: add 'Paddy name,sheet name' lines to data/team_aliases.csv.")
    if unmapped:
        print(f"\n{len(unmapped)} Paddy market types not used yet -> data/oddspapi/unmapped_markets.csv "
              "(send it to Claude to add the useful ones).")
    if not fixtures:
        print("\nNo games came back. Either Paddy has no prices up yet for these leagues, or the free plan "
              "doesn't include Paddy. Send Claude data/oddspapi/last_paddy_reply.json and this output.")
    print("\nNext: python src/paper_trade.py add")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "closing":
        closing()
        return
    if len(sys.argv) > 1 and sys.argv[1] == "dump":
        dump_markets(" ".join(sys.argv[2:]) or "Man City")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "fixtures":
        fixtures()
        return
    if len(sys.argv) > 1 and sys.argv[1] == "leagues":
        build_league_map(force=True)
        print(f"\nRequests used: {requests_used}")
        return
    global OFFLINE
    OFFLINE = len(sys.argv) > 1 and sys.argv[1] == "offline"
    run()


if __name__ == "__main__":
    main()
