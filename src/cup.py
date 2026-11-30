"""Champions League (and other cups): EVERY main market - match result, goals, both teams to score,
team goals, first-half goals, corners - priced for each game, with the value bets pulled out.

  python src/cup.py                         Champions League games in the next 2 days
  python src/cup.py "europa league" 3       another competition, next 3 days
  python src/cup.py offline                 re-run on the last saved replies (0 requests)

Costs 2 requests (Paddy + Pinnacle). A re-run within 30 minutes reuses the saved replies for free.

The main model can't rate cup games (a Serie A rating isn't on the same scale as a Premier League one),
so each market uses the best yardstick that DOES work across leagues:

  Match result, goals, BTTS   Pinnacle's prices with the margin removed. Pinnacle is the sharpest
                              bookie (the one the closing-line check already uses), so "Paddy price
                              above Pinnacle's fair price" is the classic value bet. Lines Pinnacle doesn't
                              show (team goals etc.) come from a goals model fitted to Pinnacle's result +
                              over/under 2.5 prices. If Pinnacle isn't on your plan, it fits to Paddy's own
                              prices instead - then it can only spot Paddy lines that disagree with each other.
  First-half goals            As before: each team's own first-half habit from your database, mixed
                              with Paddy using the weight tune_blend.py earned (0.75 model).
  Corners                     Each team's corners for and against compared with its own league's average
                              (so it travels between leagues), then mixed with Paddy using the corners
                              weight (0.35 model). 'Most corners' is shown but flagged: not proven yet.

Untested on cup games: research picks. Everything is saved to data/cup_all_markets.csv and the full
game-by-game list to data/cup_all_markets.txt.
"""
import json
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_paddy as fp  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT_CSV = ROOT / "data" / "cup_all_markets.csv"
OUT_TXT = ROOT / "data" / "cup_all_markets.txt"
PICKS = ROOT / "data" / "cup_picks.csv"
BLEND = ROOT / "data" / "market_blend.csv"
SHARP = "pinnacle"          # assumption: OddsPapi's name for Pinnacle
NORMAL_SHARE = 0.44         # assumption: typical share of goals in the first half
PRIOR_GOALS = 40            # goals' worth of 'normal' mixed into each team's first-half share
PRIOR_GAMES = 10            # games' worth of 'league average' mixed into each team's corners numbers
CORNER_K = 0.03             # assumption: corners spread if the database has no measured value
TYPICAL_MARGIN = 1.06       # assumption: for a line where Paddy shows one side only
SUSPECT = 0.20              # edges above this are usually model errors (1 win in 20 at the weekend)
REUSE_MINUTES = 30
MAXG = 10

SHARE_SQL = """
WITH g AS (
  SELECT home_team AS team, home_goals + away_goals AS ft, home_goals_ht + away_goals_ht AS ht, season
  FROM matches WHERE home_goals_ht IS NOT NULL
  UNION ALL
  SELECT away_team, home_goals + away_goals, home_goals_ht + away_goals_ht, season
  FROM matches WHERE home_goals_ht IS NOT NULL
)
SELECT team, SUM(ft) AS ft, SUM(ht) AS ht, COUNT(*) AS games
FROM g WHERE season >= (SELECT CAST(CAST(MAX(season) AS INT) - 101 AS VARCHAR) FROM matches)
GROUP BY team
"""

CORNERS_SQL = """
WITH t AS (
  SELECT m.home_team AS team, m.div, h.corners AS cf, a.corners AS ca, 'home' AS venue, m.season
  FROM matches m
  JOIN team_match_stats h ON h.match_id = m.match_id AND h.venue = 'home'
  JOIN team_match_stats a ON a.match_id = m.match_id AND a.venue = 'away'
  UNION ALL
  SELECT m.away_team, m.div, a.corners, h.corners, 'away', m.season
  FROM matches m
  JOIN team_match_stats h ON h.match_id = m.match_id AND h.venue = 'home'
  JOIN team_match_stats a ON a.match_id = m.match_id AND a.venue = 'away'
)
SELECT * FROM t
WHERE cf IS NOT NULL AND ca IS NOT NULL
  AND season >= (SELECT CAST(CAST(MAX(season) AS INT) - 101 AS VARCHAR) FROM matches)
"""


# ---------------------------------------------------------------- maths helpers
def pois(lam, n=MAXG + 1):
    k = np.arange(n)
    return np.exp(-lam) * lam ** k / np.array([math.factorial(i) for i in k])


def nb_pmf(mu, k, n=41):
    if k <= 1e-9:
        return pois(mu, n)
    r = 1 / k
    p = mu / (r + mu)
    out = np.zeros(n)
    out[0] = (r / (r + mu)) ** r
    for j in range(n - 1):
        out[j + 1] = out[j] * (j + r) / (j + 1) * p
    return out


def p_over_lam(lam, line):
    return 1 - pois(lam)[: int(math.floor(line)) + 1].sum()


def total_from_over25(p):
    lo, hi = 0.2, 6.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if p_over_lam(mid, 2.5) < p else (lo, mid)
    return (lo + hi) / 2


GRID = np.arange(0.10, 4.51, 0.02)


def fit_goals(p_home, p_away, p_over25):
    """Find home and away expected goals whose Poisson chances best match the result + over 2.5 chances."""
    k = np.arange(MAXG + 1)
    fact = np.array([math.factorial(i) for i in k], float)
    P = np.exp(-GRID[:, None]) * GRID[:, None] ** k / fact          # grid x goals
    lower = np.tril(np.ones((MAXG + 1, MAXG + 1)), -1)             # [i, j] = 1 if i > j
    tot_le2 = np.zeros((MAXG + 1, MAXG + 1))
    for i in range(3):
        for j in range(3 - i):
            tot_le2[i, j] = 1
    # chances for every (home lambda, away lambda) pair
    ph = np.einsum("ai,ij,bj->ab", P, lower, P)
    pa = np.einsum("ai,ji,bj->ab", P, lower, P)
    po = 1 - np.einsum("ai,ij,bj->ab", P, tot_le2, P)
    err = (ph - p_home) ** 2 + (pa - p_away) ** 2 + (po - p_over25) ** 2
    a, b = np.unravel_index(np.argmin(err), err.shape)
    return float(GRID[a]), float(GRID[b])


def two_way_fair(lines, a, b):
    """Chance of side a with the margin removed (None if neither side priced)."""
    pa_, pb_ = lines.get(a), lines.get(b)
    if pa_ and pb_:
        return (1 / pa_) / (1 / pa_ + 1 / pb_)
    if pa_:
        return (1 / pa_) / TYPICAL_MARGIN
    if pb_:
        return 1 - (1 / pb_) / TYPICAL_MARGIN
    return None


def three_way_fair(lines, keys):
    ps = [lines.get(k) for k in keys]
    if not all(ps):
        return None
    inv = [1 / p for p in ps]
    s = sum(inv)
    return [x / s for x in inv]


# ---------------------------------------------------------------- OddsPapi
def fetch(slug, tid, offline):
    fp.CACHE.mkdir(parents=True, exist_ok=True)
    f = fp.CACHE / f"cup_{slug}_{tid}.json"
    fresh = f.exists() and datetime.now() - datetime.fromtimestamp(f.stat().st_mtime) < timedelta(minutes=REUSE_MINUTES)
    if offline or fresh:
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8")), True
        if offline:
            return [], True
    try:
        data = fp.get("odds-by-tournaments", bookmaker=slug, tournamentIds=str(tid), oddsFormat="decimal")
    except SystemExit:
        if slug == fp.BOOKMAKER:
            raise
        print(f"  (couldn't get {slug} prices: see the message above. Carrying on without them.)")
        return [], False
    f.write_text(json.dumps(data), encoding="utf-8")
    return data, False


def book_lines(fx, slug, minfo, h, a):
    """All prices one bookie has for one game, as text lines. Adds team goal totals, which the
    weekly sheet doesn't use: '{team} over 1.5'."""
    old = fp.BOOKMAKER
    fp.BOOKMAKER = slug
    try:
        lines = fp.paddy_lines(fx, minfo, h, a)
    finally:
        fp.BOOKMAKER = old
    book = (fx.get("bookmakerOdds") or {}).get(slug) or {}
    for mid, mk in (book.get("markets") or {}).items():
        m = minfo.get(str(mid))
        if not m or m["period"].lower() != "fulltime" or m["type"].lower() not in ("teamtotals-team1", "teamtotals-team2"):
            continue
        ln = m["handicap"]
        if ln is None or abs(float(ln) % 1 - 0.5) > 1e-9:
            continue
        team = h if m["type"].lower().endswith("team1") else a
        for oid, oc in (mk.get("outcomes") or {}).items():
            for pl in (oc.get("players") or {}).values():
                price = pl.get("price")
                if not price or price <= 1 or pl.get("active") is False:
                    continue
                o = m["outcomes"].get(str(oid), "").lower()
                side = "over" if o.startswith("over") else "under" if o.startswith("under") else None
                if side:
                    lines[f"{team} {side} {float(ln):g}"] = price
    return lines


def fx_key(fx):
    return str(fx.get("fixtureId", fx.get("id", "")))


def find_tournament(name):
    tours = fp.as_list(fp.cached("tournaments.json", "tournaments", 30, sportId=fp.SOCCER))
    want = fp.norm(name)
    hits = [t for t in tours if want in fp.norm(t.get("tournamentName", ""))
            and not any(w in fp.norm(t.get("tournamentName", "")) for w in ("women", "youth", "u19", "qualif"))]
    hits.sort(key=lambda t: -(t.get("futureFixtures") or t.get("upcomingFixtures") or 0))
    return hits[0] if hits else None


# ---------------------------------------------------------------- database numbers
def team_numbers():
    con = duckdb.connect(str(fp.DB_PATH), read_only=True)
    shares = con.execute(SHARE_SQL).df()
    corners = con.execute(CORNERS_SQL).df()
    try:
        d = con.execute("SELECT AVG(k) FROM team_model_dispersion WHERE stat = 'corners'").fetchone()[0]
        k = float(d) if d is not None and not np.isnan(d) else CORNER_K
    except duckdb.Error:
        k = CORNER_K
    con.close()

    shares["share"] = (shares["ht"] + NORMAL_SHARE * PRIOR_GOALS) / (shares["ft"] + PRIOR_GOALS)
    share_of = dict(zip(shares["team"], shares["share"]))

    lg = corners.groupby("div")["cf"].mean()                       # league average corners per team per game
    corners["lg"] = corners["div"].map(lg)
    corners["r_for"] = corners["cf"] / corners["lg"]
    corners["r_against"] = corners["ca"] / corners["lg"]
    g = corners.groupby("team").agg(n=("cf", "size"), r_for=("r_for", "sum"), r_against=("r_against", "sum"),
                                    lg=("lg", "mean"), cf=("cf", "mean"), ca=("ca", "mean"))
    g["att"] = (g["r_for"] + PRIOR_GAMES) / (g["n"] + PRIOR_GAMES)
    g["dfn"] = (g["r_against"] + PRIOR_GAMES) / (g["n"] + PRIOR_GAMES)
    side = corners.groupby("venue")["cf"].mean()
    overall = corners["cf"].mean()
    c = dict(att=g["att"].to_dict(), dfn=g["dfn"].to_dict(), lg=g["lg"].to_dict(),
             home_f=side.get("home", overall) / overall, away_f=side.get("away", overall) / overall,
             overall=overall, k=k)
    pool = sorted(set(share_of) | set(c["att"]))
    return share_of, c, pool


# ---------------------------------------------------------------- one game
def price_game(h, a, hn, an, pad, sharp, share_of, cn, w_fh, w_c):
    rows = []

    def add(market, bet, chance, basis, price=None):
        price = price or pad.get(bet)
        if not price or chance is None or not (0 < chance < 1):
            return
        rows.append(dict(market=market, bet=bet, price=price, chance=round(chance, 3), fair=round(1 / chance, 2),
                         edge=round(price * chance - 1, 3), basis=basis))

    # --- goals: what are we fitting to?
    src_lines, src = (sharp, "Pinnacle") if sharp and three_way_fair(sharp, [h, "draw", a]) and \
        sharp.get("over 2.5") and sharp.get("under 2.5") else (pad, "Paddy")
    res = three_way_fair(src_lines, [h, "draw", a])
    p_o25 = two_way_fair(src_lines, "over 2.5", "under 2.5")
    info = dict(fit_to=src)
    if res and p_o25:
        lh, la = fit_goals(res[0], res[2], p_o25)
    elif p_o25:
        tot = total_from_over25(p_o25)
        lh, la = tot * 0.55, tot * 0.45
        info["fit_to"] += " (no result prices)"
    else:
        return rows, None
    info.update(exp_home_goals=round(lh, 2), exp_away_goals=round(la, 2))
    ph_, pa_ = pois(lh), pois(la)
    M = np.outer(ph_, pa_)
    M /= M.sum()
    i, j = np.indices(M.shape)
    fitted = {h: M[i > j].sum(), "draw": M[i == j].sum(), a: M[i < j].sum(),
              "btts yes": M[(i > 0) & (j > 0)].sum()}
    fitted["btts no"] = 1 - fitted["btts yes"]
    for ln in (0.5, 1.5, 2.5, 3.5, 4.5, 5.5):
        fitted[f"over {ln:g}"] = M[i + j > ln].sum()
        fitted[f"under {ln:g}"] = 1 - fitted[f"over {ln:g}"]
        for team, dist in ((h, ph_), (a, pa_)):
            o = 1 - dist[: int(ln) + 1].sum() / dist.sum()
            fitted[f"{team} over {ln:g}"], fitted[f"{team} under {ln:g}"] = o, 1 - o
    sharp_res = three_way_fair(sharp, [h, "draw", a]) if sharp else None

    def goals_chance(bet, partner):
        if sharp and sharp.get(bet) and sharp.get(partner):
            return two_way_fair(sharp, bet, partner), "Pinnacle fair"
        return fitted.get(bet), f"goals model fitted to {src}"

    for k_, sel in enumerate([h, "draw", a]):
        if sharp_res:
            add("Match result", sel, sharp_res[k_], "Pinnacle fair")
        else:
            add("Match result", sel, fitted[sel], f"goals model fitted to {src}")
    for ln in (0.5, 1.5, 2.5, 3.5, 4.5, 5.5):
        for s1, s2 in (("over", "under"), ("under", "over")):
            ch, basis = goals_chance(f"{s1} {ln:g}", f"{s2} {ln:g}")
            add("Goals", f"{s1} {ln:g}", ch, basis)
            for team in (h, a):
                ch, basis = goals_chance(f"{team} {s1} {ln:g}", f"{team} {s2} {ln:g}")
                add(f"Goals: {team}", f"{team} {s1} {ln:g}", ch, basis)
    for s1, s2 in (("btts yes", "btts no"), ("btts no", "btts yes")):
        ch, basis = goals_chance(s1, s2)
        add("Both teams score", s1, ch, basis)

    # --- first half: team habits x total goals, mixed with Paddy
    sh_h, sh_a = share_of.get(hn, NORMAL_SHARE), share_of.get(an, NORMAL_SHARE)
    lam_fh = (lh + la) * (sh_h + sh_a) / 2
    info.update(exp_1st_half=round(lam_fh, 2), home_1h_share=round(sh_h, 3) if hn in share_of else "normal",
                away_1h_share=round(sh_a, 3) if an in share_of else "normal")
    for ln in (0.5, 1.5, 2.5):
        mo = p_over_lam(lam_fh, ln)
        po = two_way_fair(pad, f"first half over {ln:g}", f"first half under {ln:g}")
        if po is None:
            continue
        add("First-half goals", f"first half over {ln:g}", w_fh * mo + (1 - w_fh) * po, f"model {w_fh:.2f} + Paddy")
        add("First-half goals", f"first half under {ln:g}", w_fh * (1 - mo) + (1 - w_fh) * (1 - po),
            f"model {w_fh:.2f} + Paddy")

    # --- corners: ratios to own league, mixed with Paddy
    base = np.mean([cn["lg"].get(hn, cn["overall"]), cn["lg"].get(an, cn["overall"])])
    mu_h = base * cn["home_f"] * cn["att"].get(hn, 1.0) * cn["dfn"].get(an, 1.0)
    mu_a = base * cn["away_f"] * cn["att"].get(an, 1.0) * cn["dfn"].get(hn, 1.0)
    info.update(exp_home_corners=round(mu_h, 1), exp_away_corners=round(mu_a, 1),
                corners_known=("both" if hn in cn["att"] and an in cn["att"] else
                               "one" if (hn in cn["att"] or an in cn["att"]) else "neither"))
    dh, da = nb_pmf(mu_h, cn["k"]), nb_pmf(mu_a, cn["k"])
    tot = np.convolve(dh, da)
    mix = f"model {w_c:.2f} + Paddy"
    for ln in (6.5, 7.5, 8.5, 9.5, 10.5, 11.5, 12.5, 13.5):
        mo = tot[int(ln) + 1:].sum()
        po = two_way_fair(pad, f"corners over {ln:g}", f"corners under {ln:g}")
        if po is None:
            continue
        add("Corners", f"corners over {ln:g}", w_c * mo + (1 - w_c) * po, mix)
        add("Corners", f"corners under {ln:g}", w_c * (1 - mo) + (1 - w_c) * (1 - po), mix)
    for team, d in ((h, dh), (a, da)):
        for ln in (1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5):
            mo = d[int(ln) + 1:].sum()
            po = two_way_fair(pad, f"corners {team} over {ln:g}", f"corners {team} under {ln:g}")
            if po is None:
                continue
            add(f"Corners: {team}", f"corners {team} over {ln:g}", w_c * mo + (1 - w_c) * po, mix)
            add(f"Corners: {team}", f"corners {team} under {ln:g}", w_c * (1 - mo) + (1 - w_c) * (1 - po), mix)
    cdf_a = np.cumsum(da)
    hm = float((dh[1:] * cdf_a[:-1]).sum())
    tie = float((dh * da).sum())
    model_most = [hm, tie, 1 - hm - tie]
    keys = [f"corners {h} most", "corners tie", f"corners {a} most"]
    pm = three_way_fair(pad, keys)
    if pm:
        for k_, key in enumerate(keys):
            add("Most corners (unproven)", key, w_c * model_most[k_] + (1 - w_c) * pm[k_], mix)
    return rows, info


# ---------------------------------------------------------------- main
def main():
    args = [x for x in sys.argv[1:] if x.lower() != "offline"]
    offline = len(args) != len(sys.argv) - 1
    name = args[0] if args else "champions league"
    days = float(args[1]) if len(args) > 1 else 2
    t = find_tournament(name)
    if not t:
        print(f"Couldn't find '{name}' in OddsPapi's list (data/oddspapi/tournaments.json).")
        return
    print(f"{t['tournamentName']} (OddsPapi id {t['tournamentId']})")

    w_fh, w_c = 0.75, 0.35
    if BLEND.exists():
        b = pd.read_csv(BLEND).set_index("family")["model_weight"]
        w_fh, w_c = float(b.get("First-half goals", w_fh)), float(b.get("Corners", w_c))

    share_of, cn, pool = team_numbers()
    aliases = fp.load_aliases()

    def db_name(n):
        n = aliases.get(n, n)
        if n in share_of or n in cn["att"]:
            return n
        sc = sorted(((fp.similarity(n, x), x) for x in pool), reverse=True)
        return sc[0][1] if sc and sc[0][0] >= 0.85 else None

    paddy_raw, reused_p = fetch(fp.BOOKMAKER, t["tournamentId"], offline)
    sharp_raw, reused_s = fetch(SHARP, t["tournamentId"], offline)
    fixtures, sharp_fx = fp.as_list(paddy_raw), fp.as_list(sharp_raw)
    if not fixtures:
        print("No Paddy prices in the reply." + (" (offline: run once without 'offline' first)" if offline else ""))
        return
    names = fp.team_names(fixtures)
    minfo = fp.market_info()
    sharp_by_key = {fx_key(f): f for f in sharp_fx}
    sharp_by_teams = {}
    for f in sharp_fx:
        hh, aa = fp.fixture_teams(f, names)
        sharp_by_teams[(hh, aa)] = f

    now = pd.Timestamp.now(tz="UTC")
    rows, infos, n_sharp = [], [], 0
    for fx in fixtures:
        h, a = fp.fixture_teams(fx, names)
        start = fp.kickoff(fx)
        if not (h and a and start is not None) or start < now or start > now + pd.Timedelta(days=days):
            continue
        pad = book_lines(fx, fp.BOOKMAKER, minfo, h, a)
        sfx = sharp_by_key.get(fx_key(fx)) or sharp_by_teams.get((h, a))
        sharp = book_lines(sfx, SHARP, minfo, h, a) if sfx else {}
        n_sharp += bool(sharp)
        hn, an = db_name(h), db_name(a)
        r, info = price_game(h, a, hn, an, pad, sharp, share_of, cn, w_fh, w_c)
        if info is None:
            continue
        when = start.tz_convert("Europe/London")
        for x in r:
            x.update(kickoff=when.strftime("%a %d %b %H:%M"), match=f"{h} v {a}")
        rows += r
        infos.append(dict(kickoff=when.strftime("%a %d %b %H:%M"), match=f"{h} v {a}", **info))

    if not rows:
        print("No games with Paddy prices in that window yet.")
        print(f"Requests used: {fp.requests_used}")
        return
    d = pd.DataFrame(rows)[["kickoff", "match", "market", "bet", "price", "chance", "fair", "edge", "basis"]]
    gi = pd.DataFrame(infos)
    pd.set_option("display.width", 250, "display.max_columns", 20, "display.max_colwidth", 40)

    print(f"\n{len(gi)} games. Pinnacle prices found for {n_sharp} of them"
          + ("" if n_sharp else " (so match result and goals only show where Paddy's own lines disagree)")
          + f". Weights: first half {w_fh:.2f} model, corners {w_c:.2f} model.")
    print("Paddy lines priced, by market:")
    print("  " + ", ".join(f"{m.split(':')[0]} {n}" for m, n in
                           d.assign(m=d["market"].str.split(":").str[0]).groupby("m").size().items()))

    val = d[(d["edge"] > 0.02) & (d["edge"] <= SUSPECT)]
    print(f"\nVALUE (edge 2-{SUSPECT:.0%}), highest chance first:")
    print(val.sort_values("chance", ascending=False).to_string(index=False) if len(val) else "  none")
    sus = d[d["edge"] > SUSPECT]
    if len(sus):
        print(f"\nSUSPECT (edge over {SUSPECT:.0%}: usually the model is wrong, not Paddy). Not for slips:")
        print(sus.sort_values("edge", ascending=False).to_string(index=False))

    print("\nGame by game (expected numbers):")
    print(gi.to_string(index=False))

    with open(OUT_TXT, "w", encoding="utf-8") as f:
        f.write(f"{t['tournamentName']} - every Paddy line, {datetime.now():%a %d %b %H:%M}\n")
        f.write("chance = our best estimate. fair = the price that would be break-even. "
                "edge = price x chance - 1 (above 0 = value).\n")
        for _, g in gi.iterrows():
            f.write(f"\n===== {g['kickoff']}  {g['match']}\n")
            f.write(f"expected goals {g['exp_home_goals']}-{g['exp_away_goals']} (fitted to {g['fit_to']}), "
                    f"first half {g['exp_1st_half']}, corners {g['exp_home_corners']}-{g['exp_away_corners']} "
                    f"(teams in database: {g['corners_known']})\n")
            part = d[d["match"] == g["match"]].sort_values(["market", "bet"])
            f.write(part[["market", "bet", "price", "chance", "fair", "edge", "basis"]].to_string(index=False) + "\n")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    d.assign(logged_at=stamp, competition=t["tournamentName"]).to_csv(OUT_CSV, index=False)
    old = pd.read_csv(PICKS) if PICKS.exists() else pd.DataFrame()
    pd.concat([old, d.assign(logged_at=stamp, competition=t["tournamentName"])], ignore_index=True) \
        .drop_duplicates(["match", "bet"], keep="last").to_csv(PICKS, index=False)
    print(f"\nEvery line for every game -> data/cup_all_markets.txt  ({len(d)} lines)")
    print(f"Requests used: {fp.requests_used} (free plan: 250 a month)"
          + ("  [reused saved replies]" if reused_p and fp.requests_used == 0 else ""))


if __name__ == "__main__":
    main()
