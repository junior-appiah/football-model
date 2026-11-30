"""Value bets the simple, proven way: Paddy's price against PINNACLE's fair price.

  python src/sharp.py              next 3 days
  python src/sharp.py 7            next 7 days
  python src/sharp.py offline      re-run on the saved replies (0 requests)

Pinnacle is the sharpest bookmaker: its prices, with its small margin taken off, are the best
estimate of the true chance there is. When Paddy pays MORE than that fair price, that is a value bet.
Our own model isn't needed for this (tune_blend showed it doesn't beat Paddy yet).

Costs about 4 requests (Pinnacle for 20 leagues). Paddy's prices are reused from 'week.py before'
if they are under 3 hours old, otherwise fetched again (about 4 more).
Picks are logged to data/paper_trades.csv as source 'pinnacle value', so 'week.py after' settles
and reports them like everything else. The list is saved to data/output/sharp_bets.txt.

Groups:
  Likely      Pinnacle chance 75%+, price 1.10+: the most likely lines, closest to fair price.
  Value       Paddy beats Pinnacle's fair price by 2-15%, price under 6.
  Long shots  The same, price 6 or more.
Edges over 15% are listed separately as CHECK: usually Paddy hasn't updated or the lines differ.
"""
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_paddy as fp  # noqa: E402
import paper_trade as pt  # noqa: E402
from cup import book_lines, three_way_fair  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "output" / "sharp_bets.txt"
SHARP = "pinnacle"
PADDY_REUSE_HOURS = 3
SHARP_REUSE_MINUTES = 30
VALUE_EDGE = (0.02, 0.15)
LONG_SHOT_PRICE = 6.0
LIKELY_MIN_CHANCE, LIKELY_MIN_PRICE = 0.75, 1.10


# ---------------------------------------------------------------- replies
def reply(slug, ids, offline):
    f = fp.CACHE / ("last_paddy_reply.json" if slug == fp.BOOKMAKER else f"last_{slug}_reply.json")
    age = (datetime.now() - datetime.fromtimestamp(f.stat().st_mtime)) if f.exists() else None
    limit = timedelta(hours=PADDY_REUSE_HOURS) if slug == fp.BOOKMAKER else timedelta(minutes=SHARP_REUSE_MINUTES)
    if f.exists() and (offline or age < limit):
        return json.loads(f.read_text(encoding="utf-8"))
    if offline:
        return []
    out = []
    for i in range(0, len(ids), fp.CHUNK):
        try:
            out += fp.as_list(fp.get("odds-by-tournaments", bookmaker=slug, tournamentIds=",".join(ids[i:i + fp.CHUNK]),
                                     oddsFormat="decimal"))
        except SystemExit:
            print(f"Couldn't get {slug} prices (see the message above).")
            if slug == fp.BOOKMAKER:
                raise
            return []
    fp.CACHE.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out), encoding="utf-8")
    return out


# ---------------------------------------------------------------- names
def team_pools():
    con = duckdb.connect(str(fp.DB_PATH), read_only=True)
    leagues = con.execute("SELECT div, league_name FROM leagues").df()
    season = con.execute("SELECT MAX(season) FROM matches").fetchone()[0]
    teams = con.execute(f"""SELECT DISTINCT div, home_team AS team FROM matches WHERE season = '{season}'
                            UNION SELECT DISTINCT div, away_team FROM matches WHERE season = '{season}'""").df()
    con.close()
    return dict(zip(leagues["league_name"], leagues["div"])), {d: list(g["team"]) for d, g in teams.groupby("div")}


def best_name(n, pool, aliases):
    n2 = aliases.get(n, n)
    if n2 in pool:
        return n2
    words = set(fp.norm(n2).split())
    sc = sorted(((fp.similarity(n2, t), len(words & set(fp.norm(t).split())), t) for t in pool), reverse=True)
    if not sc or sc[0][0] < 0.75 or (len(sc) > 1 and sc[1][:2] == sc[0][:2]):
        return None
    return sc[0][2]


# ---------------------------------------------------------------- lines
def sheet_style(text, h, a, H, A):
    """OddsPapi line text -> (market, selection, partner texts) in the paper-trade log's style.
    Team 'under' lines are skipped because the settler only checks team overs."""
    if text == h:
        return "Match result", H, None
    if text == a:
        return "Match result", A, None
    if text == "draw":
        return "Match result", "Draw", None
    if text in ("btts yes", "btts no"):
        return "Both teams to score", "Yes" if text.endswith("yes") else "No", None
    m = re.fullmatch(r"(first half )?(over|under) ([\d.]+)", text)
    if m:
        return ("First-half goals total" if m.group(1) else "Goals total"), f"{m.group(2)} {m.group(3)}", None
    m = re.fullmatch(r"corners (over|under) ([\d.]+)", text)
    if m:
        return "Corners total", f"{m.group(1)} {m.group(2)}", None
    if text == f"corners {h} most":
        return "Most corners", f"{H} most", None
    if text == f"corners {a} most":
        return "Most corners", f"{A} most", None
    if text == "corners tie":
        return "Most corners", "tie", None
    for team, T in ((h, H), (a, A)):
        m = re.fullmatch(re.escape(f"corners {team} ") + r"over ([\d.]+)", text)
        if m:
            return f"Corners: {T}", f"over {m.group(1)}", None
        m = re.fullmatch(re.escape(f"{team} ") + r"over ([\d.]+)", text)
        if m:
            return f"Goals: {T}", f"over {m.group(1)}", None
    return None


def partner(text, h, a):
    """The other side(s) of a line, for removing Pinnacle's margin."""
    if text in (h, a, "draw"):
        return [h, "draw", a]
    if text.startswith("corners ") and (text.endswith(" most") or text == "corners tie"):
        return [f"corners {h} most", "corners tie", f"corners {a} most"]
    if text in ("btts yes", "btts no"):
        return ["btts yes", "btts no"]
    m = re.fullmatch(r"(.*)(over|under) ([\d.]+)", text)
    if m:
        return [f"{m.group(1)}over {m.group(3)}", f"{m.group(1)}under {m.group(3)}"]
    return None


def fair_chance(text, sharp, h, a):
    side = partner(text, h, a)
    if not side or text not in sharp:
        return None
    if len(side) == 3:
        f = three_way_fair(sharp, side)
        return f[side.index(text)] if f else None
    if not all(s in sharp for s in side):
        return None
    inv = [1 / sharp[s] for s in side]
    return inv[side.index(text)] / sum(inv)


def label(market, sel):
    if market == "Match result":
        return "draw" if sel == "Draw" else f"{sel} to win"
    if market == "Goals total":
        return f"{sel} goals"
    if market == "First-half goals total":
        return f"first half {sel} goals"
    if market == "Both teams to score":
        return f"both teams to score: {sel.lower()}"
    if market == "Corners total":
        return f"corners {sel} (total)"
    if market.startswith("Corners: "):
        return f"{market[9:]} corners {sel}"
    if market.startswith("Goals: "):
        return f"{market[7:]} to score {sel} goals"
    if market == "Most corners":
        return "corners: " + sel
    return f"{market}: {sel}"


# ---------------------------------------------------------------- main
def main():
    args = sys.argv[1:]
    offline = "offline" in args
    nums = [a for a in args if a.replace(".", "").isdigit()]
    days = float(nums[0]) if nums else 3
    lmap = fp.build_league_map()
    div_of, pools = team_pools()
    ids = [lmap[l] for l in fp.LEAGUES if l in lmap and l in div_of]
    id_to_league = {lmap[l]: l for l in fp.LEAGUES if l in lmap}
    paddy = fp.as_list(reply(fp.BOOKMAKER, ids, offline))
    sharp_fx = fp.as_list(reply(SHARP, ids, offline))
    if not paddy:
        print("No Paddy prices saved yet. Run 'python src/week.py before' first.")
        return
    if not sharp_fx:
        print("No Pinnacle prices came back, so there's nothing to compare. Send this output to Claude.")
        return
    names = fp.team_names(paddy + sharp_fx)
    minfo = fp.market_info()
    aliases = fp.load_aliases()
    sharp_by_id = {str(f.get("fixtureId", f.get("id", ""))): f for f in sharp_fx}

    now = pd.Timestamp.now(tz="UTC")
    rows, games, no_sharp = [], 0, 0
    for fx in paddy:
        h, a = fp.fixture_teams(fx, names)
        start = fp.kickoff(fx)
        league = id_to_league.get(str(fx.get("tournamentId")))
        if not (h and a and start is not None and league) or start < now or start > now + pd.Timedelta(days=days):
            continue
        div = div_of.get(league)
        H, A = best_name(h, pools.get(div, []), aliases), best_name(a, pools.get(div, []), aliases)
        if not (H and A):
            continue
        sfx = sharp_by_id.get(str(fx.get("fixtureId", fx.get("id", ""))))
        if not sfx:
            no_sharp += 1
            continue
        games += 1
        pad = book_lines(fx, fp.BOOKMAKER, minfo, h, a)
        shp = book_lines(sfx, SHARP, minfo, h, a)
        local = start.tz_convert("Europe/London")
        for text, price in pad.items():
            ms = sheet_style(text, h, a, H, A)
            p = fair_chance(text, shp, h, a)
            if not ms or p is None or not (0.01 < p < 0.99):
                continue
            market, sel, _ = ms
            rows.append(dict(date=local.strftime("%Y-%m-%d"), time=local.strftime("%H:%M"), league=league,
                             match=f"{H} v {A}", market=market, selection=sel, price=round(float(price), 2),
                             p=p, bet=label(market, sel)))
    print(f"Paddy v Pinnacle: {games} games compared in the next {days:g} days"
          + (f" ({no_sharp} more had no Pinnacle prices)" if no_sharp else "") + ".")
    if not rows:
        print("No lines to compare.")
        return
    d = pd.DataFrame(rows)
    d["fair"] = (1 / d["p"]).round(2)
    d["edge"] = (d["price"] * d["p"] - 1).round(3)
    d["chance"] = (d["p"] * 100).round(0).astype(int).astype(str) + "%"
    d["edge_%"] = (d["edge"] * 100).round(1)
    d = d.sort_values(["date", "time", "match"])
    cols = ["time", "league", "match", "bet", "price", "fair", "chance", "edge_%"]

    out = []
    for day, g in d.groupby("date", sort=True):
        name = datetime.strptime(day, "%Y-%m-%d").strftime("%A %d %b").upper()
        likely = g[(g["p"] >= LIKELY_MIN_CHANCE) & (g["price"] >= LIKELY_MIN_PRICE)]
        likely = likely.sort_values("edge", ascending=False).drop_duplicates("match") \
            .sort_values("p", ascending=False).head(10)
        val = g[g["edge"].between(*VALUE_EDGE)]
        value = val[val["price"] < LONG_SHOT_PRICE].sort_values("edge", ascending=False).drop_duplicates("match")
        longs = val[val["price"] >= LONG_SHOT_PRICE].sort_values("edge", ascending=False).drop_duplicates("match")
        check = g[g["edge"] > VALUE_EDGE[1]]
        out.append(f"\n{'=' * 22} {name} {'=' * 22}")
        n = 1
        for title, part, c in (("LIKELY (Pinnacle chance 75%+; 'fair' is the break-even price)", likely, cols),
                               (f"VALUE (Paddy beats Pinnacle's fair price by 2-15%), {len(value)} games", value, cols),
                               ("LONG SHOTS (value at 6.0 or more)", longs, cols)):
            out.append("\n" + title)
            if part.empty:
                out.append("  none")
                continue
            part = part.sort_values(["time", "match"]).reset_index(drop=True)
            part.insert(0, "#", range(n, n + len(part)))
            n += len(part)
            out.append(part[["#"] + c].to_string(index=False))
        if len(check):
            out.append(f"\nCHECK ({len(check)} lines over 15%: usually a stale or different line; look before betting)")
            out.append(check.sort_values("edge", ascending=False).head(8)[cols].to_string(index=False))
    text = "\n".join(out)
    print(text)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")

    # log every value line (not just one per game) so the report can judge this method
    v = d[d["edge"].between(*VALUE_EDGE)].copy()
    if len(v):
        v["logged_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        v["source"], v["bookie"] = "pinnacle value", "Paddy"
        v["model_prob"], v["fair_decimal"], v["result"] = v["p"].round(4), v["fair"], "open"
        for c in ("profit", "closing_fair", "clv", "paddy_close", "paddy_move"):
            v[c] = np.nan
        log = pt.load_log()
        new = v[pt.COLS]
        if not log.empty:
            seen = set(map(tuple, log[pt.KEY].astype(str).values))
            new = new[[tuple(r) not in seen for r in new[pt.KEY].astype(str).values]]
        pd.concat([log, new], ignore_index=True).to_csv(pt.LOG, index=False)
        print(f"\nLogged {len(new)} new 'pinnacle value' picks -> data/paper_trades.csv")
    print(f"Saved -> data/output/sharp_bets.txt. Requests used: {fp.requests_used} (free plan: 250 a month)")


if __name__ == "__main__":
    main()
