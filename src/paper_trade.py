"""Phase 6: paper trading. Log picks without staking, settle them after the games, and report.

Weekly routine (from the project folder, (.venv) on):
  BEFORE the games
    1. python src/download_football_data.py --refresh-current
       python src/load_matches.py
       python src/team_model.py sheet
    2. (optional) Type Paddy prices for games you care about into data/paddy_prices.txt,
       the way you'd say them:
           AFC Wimbledon v Blackpool
           over 2.5 = 3/4
           corners over 9.5 = 5/6
           Wimbledon = 13/8
           draw = 12/5
       (A price can also go straight into the 'paddy_decimal' column of the sheet.)
    3. python src/paper_trade.py add
       Logs into data/paper_trades.csv:
         value (Paddy)       = Paddy's price is higher than the model's fair price
         value (best price)  = AUTOMATIC: the best price among YOUR allowed bookies
                               (data/allowed_bookies.txt) beats fair
                               (match result and over/under 2.5, every game, no typing)
         watch list          = Phase 3b patterns at any price: Eredivisie draws, Serie B draws,
                               big favourites (model chance 60%+)
  WHICH PICKS TO ACTUALLY CONSIDER
    python src/paper_trade.py picks              today's best picks (no suspect ones, sensible edges)
    python src/paper_trade.py picks 2026-11-21   another date
  AFTER the games (football-data usually adds results within a few days; assumption)
    4. python src/download_football_data.py --refresh-current
       python src/load_matches.py
       python src/paper_trade.py settle
    5. python src/paper_trade.py report

Words used:
  edge            = Paddy's price / fair price - 1 (0.10 = Paddy pays 10% more than fair)
  profit          = per £1 notional stake (no real money): won -> price - 1, lost -> -1
  CLV             = closing-line value: your price / the closing fair price - 1 (Pinnacle's closing
                    price with its cut removed, or the average bookie's where Pinnacle is missing).
                    Positive on average = you took better prices than the market's final view,
                    the fastest honest sign of a real edge. Only for match result and over/under 2.5,
                    because those are the only markets with closing prices in the data.
"""
import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "db" / "football.duckdb"
SHEET = ROOT / "data" / "output" / "price_sheet.csv"
LOG = ROOT / "data" / "paper_trades.csv"
PRICES_TXT = ROOT / "data" / "paddy_prices.txt"
PRICES_AUTO = ROOT / "data" / "paddy_prices_auto.txt"   # written by fetch_paddy.py

WATCH_DRAW_LEAGUES = {"Eredivisie", "Serie B"}
BIG_FAV = 0.60
SUSPECT_EDGE = 0.20     # an "edge" this big against real prices usually means the model is missing
                        # something (team news, a promoted team...). Logged separately as 'suspect'.
MIN_LEGS = 200          # the plan's stop rule: judge a market only after this many settled legs
KEY = ["date", "match", "market", "selection", "bookie"]
COLS = ["logged_at", "date", "league", "match", "market", "selection", "source", "bookie", "model_prob",
        "fair_decimal", "price", "edge", "result", "profit", "closing_fair", "clv", "paddy_close", "paddy_move"]
PADDY_CLOSING = ROOT / "data" / "paddy_closing.csv"   # written by fetch_paddy.py closing


def uk_date(col):
    """Excel in the UK saves dates as 14/11/2026; the sheet writes 2026-11-14. Accept both."""
    col = col.astype(str)
    iso = pd.to_datetime(col, format="%Y-%m-%d", errors="coerce")
    uk = pd.to_datetime(col, format="%d/%m/%Y", errors="coerce")
    return iso.fillna(uk).dt.strftime("%Y-%m-%d")


def load_log():
    if LOG.exists():
        log = pd.read_csv(LOG, dtype={"date": str})
        for c in COLS:
            if c not in log.columns:
                log[c] = np.nan
        return log
    return pd.DataFrame(columns=COLS)


# ---------------------------------------------------------------- typed prices
def to_decimal(txt):
    """'3/4', '3 to 4', 'evens', '1.75' -> decimal odds."""
    t = str(txt).strip().lower().replace(" to ", "/")
    if t in ("evens", "evs", "even", "1/1"):
        return 2.0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", t)
    if m:
        return round(float(m.group(1)) / float(m.group(2)) + 1, 3)
    try:
        v = float(t)
        return v if v > 1 else None
    except ValueError:
        return None


def norm(t):
    return re.sub(r"[^a-z0-9. -]", "", str(t).lower()).strip()


FAMILIES = [("corner", "Corners"), ("card", "Cards"), ("booking", "Cards"), ("shots on target", "Shots on target"),
            ("sot", "Shots on target"), ("save", "Goalkeeper saves"), ("first half", "First-half goals"),
            ("1st half", "First-half goals"), ("1h", "First-half goals"), ("ht", "First-half goals")]


def find_row(rows, text):
    """Match one typed line (left of '=') to a row of this game's price sheet. Returns index or None."""
    t = norm(text)
    home, away = rows["match"].iloc[0].split(" v ", 1)

    def team_in(t):
        for team in (home, away):
            words = [w for w in norm(team).split() if len(w) > 2 and w not in ("afc", "utd", "city", "town")]
            if norm(team) in t or any(w in t.split() for w in words):
                return team
        return None

    side = re.search(r"\b(over|under)\s*([\d.]+)", t)
    fam = next((f for k, f in FAMILIES if re.search(rf"\b{k}", t)), None)
    team = team_in(t)

    def pick(mask):
        hit = rows[mask]
        return hit.index[0] if len(hit) == 1 else None

    score = re.search(r"(\d+)\s*-\s*(\d+)", t)
    if score and not side:
        return pick((rows["market"] == "Correct score") & (rows["selection"] == f"score {score.group(1)}-{score.group(2)}"))
    if "btts" in t or "both teams" in t:
        yes = "no" not in t.split()
        return pick((rows["market"] == "Both teams to score") & (rows["selection"] == ("Yes" if yes else "No")))
    if ("most" in t or t.endswith(" tie")) and fam in ("Corners", "Cards"):
        sel = "tie" if "tie" in t else (f"{team} most" if team else None)
        return pick((rows["market"] == f"Most {fam.lower()}") & (rows["selection"] == sel)) if sel else None
    if side:
        label = f"{side.group(1)} {float(side.group(2)):g}"
        if fam == "Goalkeeper saves" and team:
            return pick((rows["market"] == f"Goalkeeper saves: {team} keeper") & (rows["selection"] == label))
        if fam and team and fam != "First-half goals":
            return pick((rows["market"] == f"{fam}: {team}") & (rows["selection"] == label))
        market = f"{fam or 'Goals'} total"
        return pick((rows["market"] == market) & (rows["selection"] == label))
    if t == "draw" or t == "x":
        return pick((rows["market"] == "Match result") & (rows["selection"] == "Draw"))
    if "win by 2" in t or "-1" in t:
        return pick((rows["market"] == "Handicap") & rows["selection"].str.startswith(team or home))
    if team:
        return pick((rows["market"] == "Match result") & (rows["selection"] == team))
    return None


def fill_from_text(sh):
    """Fetched prices first (paddy_prices_auto.txt), then typed ones (paddy_prices.txt) on top."""
    filled, problems = 0, []
    for f in (PRICES_AUTO, PRICES_TXT):
        if f.exists():
            sh, n, probs = fill_from_file(sh, f)
            filled += n
            if f == PRICES_AUTO and probs:
                problems.append(f"{len(probs)} fetched lines didn't fit the sheet (normal: Paddy offers lines we "
                                f"don't price). First: {probs[0]}")
            else:
                problems += probs
    return sh, filled, problems


def fill_from_file(sh, path):
    """Read one prices file and put each price into the sheet's paddy_decimal column."""
    filled, problems, game = 0, [], None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            # a game line, e.g. "AFC Wimbledon v Blackpool" (partial names are fine)
            words = [w for w in norm(line).replace(" vs ", " v ").split(" v ")]
            cand = sh["match"].drop_duplicates()
            if line in set(cand):
                game = line
                continue
            hits = [m for m in cand if all(any(x in norm(part) for x in w.split()) for w, part in zip(words, m.split(" v ")))]
            game = hits[0] if len(hits) == 1 else None
            if game is None:
                problems.append(f"game not found (or more than one match): {line}")
            continue
        if game is None:
            problems.append(f"no game line above: {line}")
            continue
        left, right = line.split("=", 1)
        price = to_decimal(right)
        rows = sh[sh["match"] == game]
        idx = find_row(rows, left)
        if price is None:
            problems.append(f"{game}: price not understood: {line}")
        elif idx is None:
            problems.append(f"{game}: bet not found in the sheet: {line}")
        else:
            sh.at[idx, "paddy_decimal"] = price
            filled += 1
    return sh, filled, problems


MARKET_BLEND = ROOT / "data" / "market_blend.csv"     # written by tune_blend.py


def apply_blend(sh):
    """Pull the model's chance towards Paddy's (margin removed) where results showed the model alone
    is over-confident: chance = w x model + (1 - w) x Paddy. Only rows with a Paddy price change."""
    if not MARKET_BLEND.exists():
        return sh
    import tune_blend as tb
    w = dict(pd.read_csv(MARKET_BLEND)[["family", "model_weight"]].values)
    fam = sh["market"].map(tb.family)
    rows = (sh["paddy_decimal"] > 1) & fam.isin(w.keys()) & sh["prob"].notna()
    if not rows.any():
        return sh
    part = sh[rows].copy()
    part["paddy_prob"] = tb.paddy_fair(part)
    wt = fam[rows].map(w).astype(float)
    newp = (wt * part["prob"] + (1 - wt) * part["paddy_prob"]).round(4)
    sh = sh.copy()
    sh.loc[rows, "prob"] = newp
    sh.loc[rows, "fair_decimal"] = (1 / newp).round(2)
    print("Model chances pulled towards Paddy's: " +
          ", ".join(f"{f} (model weight {v:.2f})" for f, v in w.items()))
    return sh


# ---------------------------------------------------------------- add
def add():
    if not SHEET.exists():
        print("No price sheet yet. Run: python src/team_model.py sheet")
        sys.exit(1)
    sh = pd.read_csv(SHEET, dtype={"date": str})
    sh["paddy_decimal"] = pd.to_numeric(sh["paddy_decimal"], errors="coerce")
    if "best_decimal" not in sh:
        sh["best_decimal"] = np.nan
    sh, filled, problems = fill_from_text(sh)
    if filled or problems:
        print(f"Paddy prices filled in: {filled} (fetched + typed).")
        for p in problems:
            print("  [CHECK] " + p)
        sh.to_csv(SHEET, index=False)   # keep the typed prices in the sheet too

    sh = apply_blend(sh)
    weak = sh["note"].fillna("").str.contains("league-average quality")
    is_draw_watch = (sh["market"] == "Match result") & (sh["selection"] == "Draw") & sh["league"].isin(WATCH_DRAW_LEAGUES)
    # favourites watch list switched off 24 Nov 2026: negative edge by design, lost 23p per £1 over 55 picks
    is_fav_watch = pd.Series(False, index=sh.index)

    parts = []
    for bookie, col in (("Paddy", "paddy_decimal"), ("best price", "best_decimal")):
        d = sh[pd.to_numeric(sh[col], errors="coerce") > 1].copy()
        if d.empty:
            continue
        d["price"] = pd.to_numeric(d[col])
        d["bookie"] = bookie
        if col == "best_decimal" and "best_bookie" in d:
            d["bookie"] = d["best_bookie"].fillna("").replace("", "best price")
        d["edge"] = (d["price"] / d["fair_decimal"] - 1).round(3)
        value = (d["edge"] > 0) & ~weak.loc[d.index]
        watch = is_draw_watch.loc[d.index] | is_fav_watch.loc[d.index]
        suspect = value & (d["edge"] > SUSPECT_EDGE)
        d["source"] = np.where(watch, "watch list",
                               np.where(suspect, "suspect", np.where(value, "value", "")))
        parts.append(d[d["source"] != ""])
    if not parts:
        print("No prices to log yet: type some into data/paddy_prices.txt, or run team_model.py sheet "
              "so the automatic best prices are included.")
        sys.exit(0)
    picks = pd.concat(parts)
    picks["date"] = uk_date(picks["date"])
    today = datetime.now().strftime("%Y-%m-%d")
    old_games = picks["date"] < today
    if old_games.any():
        print(f"Skipped {old_games.sum()} picks on games already played (the sheet is out of date: "
              "football-data's fixtures list for the next round isn't out yet, try again later).")
        picks = picks[~old_games]
    if picks.empty:
        print("Nothing new to log.")
        return
    picks["logged_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    picks["model_prob"] = picks["prob"]
    for c in ("profit", "closing_fair", "clv", "paddy_close", "paddy_move"):
        picks[c] = np.nan
    picks["result"] = "open"

    log = load_log()
    before = len(log)
    new = picks[COLS]
    if not log.empty:
        seen = set(map(tuple, log[KEY].astype(str).values))
        new = new[[tuple(r) not in seen for r in new[KEY].astype(str).values]]
    log = pd.concat([log, new], ignore_index=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    log.to_csv(LOG, index=False)

    print(f"\nAdded {len(log) - before} new picks -> data/paper_trades.csv (already logged ones skipped)")
    if len(new):
        print(new.groupby(["bookie", "source"]).size().rename("picks").to_string())
        paddy = new[new["bookie"] == "Paddy"]
        if len(paddy):
            print("\nYour Paddy picks, biggest edge first:")
            print(paddy.sort_values("edge", ascending=False)[["match", "market", "selection", "fair_decimal",
                                                               "price", "edge", "source"]].to_string(index=False))


# ---------------------------------------------------------------- settle
RESULT_SQL = """
SELECT m.match_id, m.match_date, m.home_team, m.away_team,
       m.home_goals AS hg, m.away_goals AS ag, m.home_goals_ht AS hht, m.away_goals_ht AS aht,
       h.corners AS hc, a.corners AS ac, h.yellows + h.reds AS hcards, a.yellows + a.reds AS acards,
       h.shots_on_target AS hsot, a.shots_on_target AS asot
FROM matches m
LEFT JOIN team_match_stats h ON h.match_id = m.match_id AND h.venue = 'home'
LEFT JOIN team_match_stats a ON a.match_id = m.match_id AND a.venue = 'away'
WHERE m.home_goals IS NOT NULL
"""

CLOSING_SQL = """
WITH c AS (
    SELECT match_id, market, selection, price,
           CASE WHEN bookmaker = 'pinnacle' THEN 1 ELSE 2 END AS pref
    FROM odds
    WHERE timing = 'closing' AND bookmaker IN ('pinnacle', 'market_avg')
),
b AS (SELECT * FROM c QUALIFY pref = MIN(pref) OVER (PARTITION BY match_id, market))
SELECT match_id, market, selection,
       (1 / price) / SUM(1 / price) OVER (PARTITION BY match_id, market) AS fair_prob
FROM b
"""

STAT_COLS = {"Corners": ("hc", "ac"), "Cards": ("hcards", "acards"), "Shots on target": ("hsot", "asot"),
             "Goals": ("hg", "ag"), "First-half goals": ("hht", "aht")}


def outcome(row, r):
    """Return True (won), False (lost) or None (can't settle) for one pick against one match result."""
    market, sel = row["market"], str(row["selection"])
    home, away = r["home_team"], r["away_team"]

    def num(x):
        return None if x is None or (isinstance(x, float) and np.isnan(x)) else float(x)

    line = re.search(r"(over|under) ([\d.]+)", sel)
    if market.endswith(" total") and line:
        h, a = STAT_COLS[market[:-6]]
        if num(r[h]) is None or num(r[a]) is None:
            return None
        total = r[h] + r[a]
        return total > float(line.group(2)) if line.group(1) == "over" else total < float(line.group(2))
    if market.startswith("Goalkeeper saves: ") and line:
        team = market[len("Goalkeeper saves: "):].replace(" keeper", "")
        sot, goals = ("asot", "ag") if team == home else ("hsot", "hg")
        if num(r[sot]) is None:
            return None
        return max(r[sot] - r[goals], 0) > float(line.group(2))
    if ": " in market and line:
        stat, team = market.split(": ", 1)
        if stat not in STAT_COLS:
            return None
        col = STAT_COLS[stat][0] if team == home else STAT_COLS[stat][1]
        if num(r[col]) is None:
            return None
        return r[col] > float(line.group(2))
    if market in ("Most corners", "Most cards"):
        h, a = STAT_COLS[market.split()[1].capitalize()]
        if num(r[h]) is None:
            return None
        if sel == "tie":
            return r[h] == r[a]
        return (r[h] > r[a]) if sel.startswith(home) else (r[a] > r[h])
    if market == "Match result":
        if sel == "Draw":
            return r["hg"] == r["ag"]
        return (r["hg"] > r["ag"]) if sel == home else (r["ag"] > r["hg"])
    if market == "Both teams to score":
        both = r["hg"] > 0 and r["ag"] > 0
        return both if sel == "Yes" else not both
    if market == "Handicap":
        return (r["hg"] - r["ag"]) >= 2 if sel.startswith(home) else (r["ag"] - r["hg"]) >= 2
    if market == "Correct score":
        nums = re.findall(r"\d+", sel)
        if len(nums) != 2:
            return None
        return r["hg"] == int(nums[0]) and r["ag"] == int(nums[1])
    return None


def settle():
    log = load_log()
    if log.empty:
        print("No picks logged yet. Run: python src/paper_trade.py add")
        sys.exit(0)
    con = duckdb.connect(str(DB_PATH), read_only=True)
    res = con.execute(RESULT_SQL).df()
    closing = con.execute(CLOSING_SQL).df()
    con.close()
    res["match_date"] = pd.to_datetime(res["match_date"]).dt.date
    by_teams = {(h, a): g for (h, a), g in res.groupby(["home_team", "away_team"])}
    close_map = {(m, mk, s): p for m, mk, s, p in closing.itertuples(index=False)}

    settled_now = 0
    # open picks get settled; already-settled ones missing closing-line value get it filled in
    todo = (log["result"] == "open") | (log["clv"].isna() & log["result"].isin(["won", "lost"]))
    for i, row in log[todo].iterrows():
        home, away = row["match"].split(" v ", 1)
        g = by_teams.get((home, away))
        if g is None:
            continue
        d = pd.to_datetime(uk_date(pd.Series([row["date"]])).iloc[0]).date()
        g = g[(pd.to_datetime(g["match_date"]) - pd.Timestamp(d)).abs() <= pd.Timedelta(days=1)]
        if g.empty:
            continue
        r = g.iloc[0]
        won = outcome(row, r)
        if won is None:
            log.at[i, "result"] = "void"
            log.at[i, "profit"] = 0.0
        else:
            log.at[i, "result"] = "won" if won else "lost"
            log.at[i, "profit"] = round(row["price"] - 1, 3) if won else -1.0
        # closing-line value where a sharp closing price exists
        key = None
        if row["market"] == "Match result":
            sel = "draw" if row["selection"] == "Draw" else ("home" if row["selection"] == home else "away")
            key = (r["match_id"], "result", sel)
        elif row["market"] == "Goals total" and str(row["selection"]).endswith("2.5"):
            key = (r["match_id"], "over_under_2_5", str(row["selection"]).split()[0])
        if key and key in close_map:
            fair = 1 / close_map[key]
            log.at[i, "closing_fair"] = round(fair, 3)
            log.at[i, "clv"] = round(row["price"] / fair - 1, 3)
        settled_now += 1

    # Paddy's own pre-kick-off price (fetch_paddy.py closing): did we beat where Paddy's price ended up?
    if PADDY_CLOSING.exists():
        pc = pd.read_csv(PADDY_CLOSING, dtype={"date": str})[KEY + ["paddy_close"]]
        log = log.drop(columns=["paddy_close"]).merge(pc, on=KEY, how="left")
        log["paddy_move"] = (log["price"] / log["paddy_close"] - 1).round(3)
    log = log[COLS]
    log.to_csv(LOG, index=False)
    still_open = int((log["result"] == "open").sum())
    print(f"Settled {settled_now} picks. Still open: {still_open} "
          "(results not in the data yet, or the game hasn't been played).")


# ---------------------------------------------------------------- report
def family(market):
    m = market.split(":")[0].replace(" total", "")
    return {"Most corners": "Corners", "Most cards": "Cards"}.get(m, m)


def report():
    log = load_log()
    done = log[log["result"].isin(["won", "lost"])].copy()
    if done.empty:
        print(f"No settled picks yet ({len(log)} logged, all open).")
        sys.exit(0)
    done["won"] = (done["result"] == "won").astype(int)
    done["family"] = done["market"].map(family)
    done["edge size"] = pd.cut(done["edge"], [-1, 0, 0.02, 0.05, 0.10, 0.25, 100],
                               labels=["below 0", "0-2%", "2-5%", "5-10%", "10-25%", "over 25%"])

    def table(by):
        g = done.groupby(by, observed=True).agg(legs=("won", "size"), won=("won", "sum"),
                                 model_said=("model_prob", "mean"), happened=("won", "mean"),
                                 avg_edge=("edge", "mean"), profit=("profit", "sum"),
                                 clv=("clv", "mean"), paddy_move=("paddy_move", "mean"))
        g["profit_per_1gbp"] = g["profit"] / g["legs"]
        sd = done.groupby(by, observed=True)["profit"].std()
        g["z"] = (g["profit_per_1gbp"] / (sd / np.sqrt(g["legs"]))).replace([np.inf, -np.inf], np.nan)
        g["verdict"] = np.where(g["legs"] < MIN_LEGS, f"too early (<{MIN_LEGS})",
                                np.where((g["profit_per_1gbp"] > 0) & (g["z"] >= 2), "looks real",
                                         np.where(g["profit_per_1gbp"] > 0, "positive, not proven", "losing")))
        g = g.round(3)
        return g.sort_index() if by == "edge size" else g.sort_values("legs", ascending=False)

    pd.set_option("display.width", 220, "display.max_columns", 20)
    print(f"Settled picks: {len(done)}  (open: {int((log['result'] == 'open').sum())})")
    print("Profit is per £1 notional stake at the price logged. 'model said' vs 'happened' checks calibration.\n")
    print("BY MARKET")
    print(table("family").to_string())
    print("\nBY EDGE SIZE (where do real edges stop and model errors start?)")
    print(table("edge size").to_string())
    print("\nBY SOURCE AND BOOKIE")
    print(table(["bookie", "source"]).to_string())
    if done["clv"].notna().any():
        c = done["clv"].dropna()
        print(f"\nCLOSING-LINE VALUE (match result and over/under 2.5 only): {len(c)} picks, "
              f"average {c.mean():+.3f}, positive on {(c > 0).mean():.0%}")
    if done["paddy_move"].notna().any():
        print("\nPADDY PRICE MOVE (your logged price vs Paddy's price just before kick-off; positive = you beat it):")
        pm = done.dropna(subset=["paddy_move"]).groupby("family")["paddy_move"].agg(
            picks="size", average="mean", positive_share=lambda x: (x > 0).mean())
        print(pm.round(3).to_string())
    print(f"\nStop rules from the plan: judge a market only after {MIN_LEGS} settled legs. "
          f"Negative CLV after {MIN_LEGS} legs -> back to the pattern hunt for that market.")


# ---------------------------------------------------------------- picks
PICK_EDGE = (0.02, 0.25)


def picks():
    """Today's picks worth considering: value or watch list, edge 2-25%, never 'suspect'."""
    sys.path.insert(0, str(ROOT / "src"))
    from team_model import to_fraction
    day = sys.argv[2] if len(sys.argv) > 2 else datetime.now().strftime("%Y-%m-%d")
    log = load_log()
    t = log[(log["date"] == day) & (log["result"] == "open")].copy()
    if t.empty:
        print(f"No open picks logged for {day}. Run: python src/week.py before")
        sys.exit(0)
    keep = t["source"].isin(["value", "watch list"]) & t["edge"].between(*PICK_EDGE)
    t = t[keep].copy()
    t["need_paddy_at_least"] = t["fair_decimal"].map(to_fraction)
    t["chance"] = (t["model_prob"] * 100).round(0).astype(int).astype(str) + "%"
    t["_paddy"] = (t["bookie"] == "Paddy").astype(int)
    t = t.sort_values(["_paddy", "edge"], ascending=[False, False])
    cols = ["league", "match", "market", "selection", "chance", "fair_decimal", "need_paddy_at_least",
            "bookie", "price", "edge", "source"]
    pd.set_option("display.width", 250, "display.max_columns", 20)
    print(f"Picks for {day} (edge {PICK_EDGE[0]:.0%}-{PICK_EDGE[1]:.0%}, no 'suspect' lines), "
          "Paddy-priced first, then biggest edge.")
    print("'bookie' = where the price is. At any other bookie, only bet if it pays at least 'need_paddy_at_least'.\n")
    print(t[cols].head(30).to_string(index=False))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["add", "settle", "report", "picks"])
    p.add_argument("date", nargs="?")
    a = p.parse_args()
    {"add": add, "settle": settle, "report": report, "picks": picks}[a.command]()


if __name__ == "__main__":
    main()
