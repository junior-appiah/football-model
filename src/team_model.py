"""Phase 4a: team-stat model and weekly fair-price sheet.

Markets covered (each from the data you already have):
  goals            home/draw/away, over/under 1.5 2.5 3.5, BTTS, home -1 handicap, top correct scores
  first-half goals over 0.5 / 1.5
  corners          total over 8.5-11.5, each team, corner match bet (most corners)
  cards            total over 2.5-5.5, each team, most cards   (cards = yellows + reds)
  shots on target  total over 7.5-9.5, each team
  goalkeeper saves each keeper over 2.5 / 3.5   (saves = opponent's shots on target - goals they scored)

How it works, in plain English:
  1. Every team gets two numbers per stat, kept up to date match by match:
       attack  = how much of the stat they make, compared with the league average
       defence = how much of it they allow opponents, compared with the league average
     Recent games count more. How much each game moves the numbers is chosen per stat
     by testing several speeds on 2015/16-2022/23 and keeping the best fit.
  2. Expected home corners = league's average home corners x home attack x away defence. Same for every stat.
  3. Expected counts become chances with a counting formula: Poisson for goals, and a
     "negative binomial" for the others (Poisson with extra spread, because corners and cards
     vary more than goals; the extra spread is measured from your data, per league).
  4. A team that changes division (promoted or relegated) starts again from its new league's
     average: its old ratings were measured against a different standard of opponent.
  5. Shrink: teams differ less than their recent numbers suggest, so each prediction is pulled
     part of the way back to the league average (how far is tuned on 2015/16-2022/23).
  6. Fair decimal odds = 1 / chance. No bookie margin is added.

Commands (from the project folder, (.venv) on):
  python src/team_model.py backtest    builds the ratings on all past games and checks calibration
                                       (when the model says 30%, did it happen about 30% of the time?)
  python src/team_model.py sheet       fair prices for upcoming fixtures -> data/output/price_sheet.csv
                                       (first run: python src/download_football_data.py --refresh-current)
"""
import argparse
import math
import re
import sys
from fractions import Fraction
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "db" / "football.duckdb"
OUT_DIR = ROOT / "data" / "output"
FIXTURES = ROOT / "data" / "raw" / "fixtures.csv"
FIXTURES_ODDSPAPI = ROOT / "data" / "raw" / "fixtures_oddspapi.csv"   # from fetch_paddy.py fixtures

ALPHA_GRID = [0.005, 0.01, 0.02, 0.03, 0.05]   # speeds tried: how far one game moves a team's rating
DEFAULT_ALPHA = 0.02
SHRINK_GRID = [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
# shrink = how much of a team's difference from the league average to trust.
# 1.0 = all of it; 0.5 = half (pulls every prediction halfway back towards the league average).
ALPHA_LEAGUE = 0.01    # how fast the league averages move
MIN_GAMES = 5          # a team needs this many rated games before we trust its numbers
MAX_K = 40             # largest count we calculate chances for
LAST_DISCOVER_SEASON = "2223"

# stat name -> (home column, away column, distribution)
STATS = {
    "goals":    ("home_goals", "away_goals", "poisson"),
    "ht_goals": ("home_goals_ht", "away_goals_ht", "poisson"),
    "corners":  ("hc", "ac", "nb"),
    "cards":    ("hcards", "acards", "nb"),
    "sot":      ("hsot", "asot", "nb"),
    "saves":    ("hsaves", "asaves", "nb"),
}

DATA_SQL = """
SELECT m.match_id, m.match_date, m.season, m.div, l.country, l.league_name,
       m.home_team, m.away_team, m.referee,
       m.home_goals, m.away_goals, m.home_goals_ht, m.away_goals_ht,
       h.corners AS hc, a.corners AS ac,
       h.yellows + h.reds AS hcards, a.yellows + a.reds AS acards,
       h.shots_on_target AS hsot, a.shots_on_target AS asot,
       -- keeper saves; blank (not 0) when shots on target are missing
       CASE WHEN a.shots_on_target IS NULL OR m.away_goals IS NULL THEN NULL
            ELSE GREATEST(a.shots_on_target - m.away_goals, 0) END AS hsaves,
       CASE WHEN h.shots_on_target IS NULL OR m.home_goals IS NULL THEN NULL
            ELSE GREATEST(h.shots_on_target - m.home_goals, 0) END AS asaves
FROM matches m
JOIN leagues l USING (div)
LEFT JOIN team_match_stats h ON h.match_id = m.match_id AND h.venue = 'home'
LEFT JOIN team_match_stats a ON a.match_id = m.match_id AND a.venue = 'away'
WHERE m.match_date IS NOT NULL
ORDER BY m.match_date, m.match_id
"""


# ---------------------------------------------------------------- ratings
def run_ratings(df, alphas=None):
    """Walk through every match in date order. For each match, record the expected stats
    using only games played BEFORE it, then update the ratings with what happened."""
    alphas = alphas or {}
    state = {"att": {}, "dfn": {}, "games": {}, "lg": {}}
    exp = {s: (np.full(len(df), np.nan), np.full(len(df), np.nan)) for s in STATS}
    lgv = {s: (np.full(len(df), np.nan), np.full(len(df), np.nan)) for s in STATS}
    trusted = np.zeros(len(df), dtype=bool)

    # starting league averages = average of that league's first season (a small, harmless peek)
    first = df.sort_values("match_date").groupby("div").head(150)
    starts = {}
    for s, (hc, ac, _) in STATS.items():
        g = first.groupby("div")[[hc, ac]].mean()
        for div, row in g.iterrows():
            starts[(div, s)] = [row[hc], row[ac]]

    cols = {s: (df[hc].to_numpy(float), df[ac].to_numpy(float)) for s, (hc, ac, _) in STATS.items()}
    divs, countries = df["div"].to_numpy(), df["country"].to_numpy()
    homes, aways = df["home_team"].to_numpy(), df["away_team"].to_numpy()
    att, dfn, games, lg = state["att"], state["dfn"], state["games"], state["lg"]
    last_div = state.setdefault("last_div", {})

    def moved(key, div):
        """A team that changes division (promoted or relegated) starts again from the league
        average, and counts as untrusted until it has played MIN_GAMES in its new division."""
        if key in last_div and last_div[key] != div:
            for s in STATS:
                att.pop((key, s), None)
                dfn.pop((key, s), None)
            games[key] = 0
        last_div[key] = div

    for i in range(len(df)):
        hk, ak = (countries[i], homes[i]), (countries[i], aways[i])
        moved(hk, divs[i])
        moved(ak, divs[i])
        trusted[i] = games.get(hk, 0) >= MIN_GAMES and games.get(ak, 0) >= MIN_GAMES
        for s in STATS:
            key = (divs[i], s)
            if key not in lg:
                lg[key] = list(starts.get(key, [np.nan, np.nan]))
            lh, la = lg[key]
            if np.isnan(lh) or np.isnan(la) or lh <= 0 or la <= 0:
                continue
            at = alphas.get(s, DEFAULT_ALPHA)
            ah, dh = att.get((hk, s), 1.0), dfn.get((hk, s), 1.0)
            aa, da = att.get((ak, s), 1.0), dfn.get((ak, s), 1.0)
            exp[s][0][i] = lh * ah * da
            exp[s][1][i] = la * aa * dh
            lgv[s][0][i], lgv[s][1][i] = lh, la
            xh, xa = cols[s][0][i], cols[s][1][i]
            if np.isnan(xh) or np.isnan(xa):
                continue
            # update: what each side produced, after allowing for the opponent's strength
            att[(hk, s)] = (1 - at) * ah + at * (xh / (lh * da))
            dfn[(ak, s)] = (1 - at) * da + at * (xh / (lh * ah))
            att[(ak, s)] = (1 - at) * aa + at * (xa / (la * dh))
            dfn[(hk, s)] = (1 - at) * dh + at * (xa / (la * aa))
            lg[key] = [(1 - ALPHA_LEAGUE) * lh + ALPHA_LEAGUE * xh,
                       (1 - ALPHA_LEAGUE) * la + ALPHA_LEAGUE * xa]
        if not np.isnan(cols["goals"][0][i]):
            games[hk] = games.get(hk, 0) + 1
            games[ak] = games.get(ak, 0) + 1

    out = df.copy()
    for s in STATS:
        out[f"exp_h_{s}"], out[f"exp_a_{s}"] = exp[s]
        out[f"lg_h_{s}"], out[f"lg_a_{s}"] = lgv[s]
    out["trusted"] = trusted
    return out, state


# ---------------------------------------------------------------- distributions
def pmf(mu, k_disp):
    """Chances of 0..MAX_K for each expected value in mu (array).
    k_disp = 0 -> Poisson. k_disp > 0 -> negative binomial with variance mu + k*mu^2.
    k_disp can be one number or one per value of mu."""
    mu = np.clip(np.asarray(mu, float), 1e-6, None)
    k = np.broadcast_to(np.asarray(k_disp, float), mu.shape)
    nb = k > 1e-9
    r = np.where(nb, 1.0 / np.where(nb, k, 1.0), 1.0)
    p = mu / (r + mu)
    out = np.zeros((len(mu), MAX_K + 1))
    out[:, 0] = np.where(nb, (r / (r + mu)) ** r, np.exp(-mu))
    for j in range(MAX_K):
        step_nb = (j + r) / (j + 1) * p
        step_po = mu / (j + 1)
        out[:, j + 1] = out[:, j] * np.where(nb, step_nb, step_po)
    return out


def total_pmf(ph, pa):
    """Chances of each total, if home and away counts are independent."""
    tot = np.zeros((ph.shape[0], 2 * MAX_K + 1))
    for i in range(MAX_K + 1):
        tot[:, i:i + MAX_K + 1] += ph[:, [i]] * pa
    return tot


def p_over(dist, line):
    return dist[:, int(np.floor(line)) + 1:].sum(axis=1)


def compare(ph, pa):
    """Chances that home > away, equal, away > home."""
    cdf_a = np.cumsum(pa, axis=1)
    home_more = (ph[:, 1:] * cdf_a[:, :-1]).sum(axis=1)
    tie = (ph * pa).sum(axis=1)
    return home_more, tie, 1 - home_more - tie


def estimate_dispersion(rated):
    """Measure the extra spread per stat per league on the discovery seasons only."""
    rows = []
    d = rated[rated["trusted"] & (rated["season"] <= LAST_DISCOVER_SEASON)]
    for s, (hc, ac, dist) in STATS.items():
        for league, g in d.groupby("league_name"):
            x = np.concatenate([g[hc].to_numpy(float), g[ac].to_numpy(float)])
            mu = np.concatenate([g[f"exp_h_{s}"].to_numpy(float), g[f"exp_a_{s}"].to_numpy(float)])
            ok = ~np.isnan(x) & ~np.isnan(mu)
            if ok.sum() < 300:
                continue
            k = 0.0
            if dist == "nb":
                k = max(0.0, float(np.mean((x[ok] - mu[ok]) ** 2 - mu[ok]) / np.mean(mu[ok] ** 2)))
            rows.append((s, league, k, int(ok.sum())))
    return pd.DataFrame(rows, columns=["stat", "league_name", "k", "n"])


def score_fit(rated, disp, s):
    """Average 'surprise' (negative log chance) of what actually happened, on discovery seasons.
    Lower = the model's chances fitted reality better."""
    hc, ac, dist = STATS[s]
    d = rated[rated["trusted"] & (rated["season"] <= LAST_DISCOVER_SEASON)]
    d = d.dropna(subset=[hc, ac, f"exp_h_{s}", f"exp_a_{s}"])
    k = 0.0
    if dist == "nb":
        kmap = dict(zip(disp.loc[disp["stat"] == s, "league_name"], disp.loc[disp["stat"] == s, "k"]))
        k = d["league_name"].map(kmap).fillna(0.0).to_numpy()
    total = 0.0
    for e, c in ((f"exp_h_{s}", hc), (f"exp_a_{s}", ac)):
        p = pmf(d[e].to_numpy(float), k)
        x = np.clip(d[c].to_numpy(int), 0, MAX_K)
        total += -np.log(np.clip(p[np.arange(len(x)), x], 1e-12, None)).mean()
    return total / 2


def apply_shrink(rated, shrinks):
    """Pull each expected value towards its league average: exp = league avg x (team factor ^ shrink)."""
    out = rated.copy()
    for s, w in shrinks.items():
        for side in ("h", "a"):
            lg, ex = out[f"lg_{side}_{s}"], out[f"exp_{side}_{s}"]
            out[f"exp_{side}_{s}"] = lg * (ex / lg) ** w
    return out


def tune(df):
    """Pick each stat's rating speed, then how much to trust team differences (shrink),
    using 2015/16-2022/23 only."""
    best = {}
    results = []
    for a in ALPHA_GRID:
        rated, _ = run_ratings(df, {s: a for s in STATS})
        disp = estimate_dispersion(rated)
        for s in STATS:
            sc = score_fit(rated, disp, s)
            results.append((s, a, sc))
            if s not in best or sc < best[s][1]:
                best[s] = (a, sc)
    alphas = {s: a for s, (a, _) in best.items()}
    rated, _ = run_ratings(df, alphas)
    shrinks = {}
    for s in STATS:
        best_w, best_sc = 1.0, np.inf
        for w in SHRINK_GRID:
            r2 = apply_shrink(rated, {s: w})
            sc = score_fit(r2, estimate_dispersion(r2), s)
            if sc < best_sc:
                best_w, best_sc = w, sc
        shrinks[s] = best_w
    return alphas, shrinks, rated


# ---------------------------------------------------------------- markets for the price sheet
LINES = {
    "goals":    {"total": [1.5, 2.5, 3.5], "team": []},
    "ht_goals": {"total": [0.5, 1.5], "team": []},
    "corners":  {"total": [8.5, 9.5, 10.5, 11.5], "team": [3.5, 4.5, 5.5]},
    "cards":    {"total": [2.5, 3.5, 4.5, 5.5], "team": [1.5, 2.5]},
    "sot":      {"total": [7.5, 8.5, 9.5], "team": [3.5, 4.5]},
    "saves":    {"total": [], "team": [2.5, 3.5]},
}
NICE = {"goals": "Goals", "ht_goals": "First-half goals", "corners": "Corners", "cards": "Cards",
        "sot": "Shots on target", "saves": "Goalkeeper saves"}


def market_rows(fx, disp):
    """fx: one row per fixture with exp_h_<stat>, exp_a_<stat>, league_name. Returns long table of fair prices."""
    rows = []
    for s, lines in LINES.items():
        dist = STATS[s][2]
        ks = fx["league_name"].map(disp.get(s, {})).fillna(np.nan).to_numpy(float)
        for idx in range(len(fx)):
            mu_h, mu_a = fx[f"exp_h_{s}"].iat[idx], fx[f"exp_a_{s}"].iat[idx]
            if np.isnan(mu_h) or np.isnan(mu_a):
                continue
            k = 0.0 if dist == "poisson" else (ks[idx] if not np.isnan(ks[idx]) else 0.1)
            ph, pa = pmf([mu_h], k), pmf([mu_a], k)
            tot = total_pmf(ph, pa)
            base = dict(date=fx["match_date"].iat[idx], league=fx["league_name"].iat[idx],
                        match=f'{fx["home_team"].iat[idx]} v {fx["away_team"].iat[idx]}')
            home, away = fx["home_team"].iat[idx], fx["away_team"].iat[idx]
            rows.append({**base, "market": NICE[s], "selection": "expected (home - away)",
                         "prob": np.nan, "note": f"{mu_h:.2f} - {mu_a:.2f}"})
            for line in lines["total"]:
                po = float(p_over(tot, line)[0])
                rows.append({**base, "market": f"{NICE[s]} total", "selection": f"over {line}", "prob": po})
                rows.append({**base, "market": f"{NICE[s]} total", "selection": f"under {line}", "prob": 1 - po})
            for line in lines["team"]:
                for team, p in ((home, ph), (away, pa)):
                    label = f"{team} keeper" if s == "saves" else team
                    rows.append({**base, "market": f"{NICE[s]}: {label}", "selection": f"over {line}",
                                 "prob": float(p_over(p, line)[0])})
            if s in ("corners", "cards"):
                hm, tie, am = compare(ph, pa)
                for sel, p in ((f"{home} most", hm[0]), ("tie", tie[0]), (f"{away} most", am[0])):
                    rows.append({**base, "market": f"Most {NICE[s].lower()}", "selection": sel, "prob": float(p)})
            if s == "goals":
                hw, dr, aw = compare(ph, pa)
                for sel, p in ((home, hw[0]), ("Draw", dr[0]), (away, aw[0])):
                    rows.append({**base, "market": "Match result", "selection": sel, "prob": float(p)})
                btts = float((1 - ph[0, 0]) * (1 - pa[0, 0]))
                rows.append({**base, "market": "Both teams to score", "selection": "Yes", "prob": btts})
                rows.append({**base, "market": "Both teams to score", "selection": "No", "prob": 1 - btts})
                grid = np.outer(ph[0, :7], pa[0, :7])
                diff = np.subtract.outer(np.arange(7), np.arange(7))
                rows.append({**base, "market": "Handicap", "selection": f"{home} -1 (win by 2+)",
                             "prob": float(grid[diff >= 2].sum())})
                top = np.dstack(np.unravel_index(np.argsort(grid.ravel())[::-1][:3], grid.shape))[0]
                for hg, ag in top:
                    rows.append({**base, "market": "Correct score", "selection": f"score {hg}-{ag}",
                                 "prob": float(grid[hg, ag])})
    out = pd.DataFrame(rows)
    order = {m: i for i, m in enumerate(dict.fromkeys(out["market"].str.split(":").str[0]))}
    out["_m"] = out["market"].str.split(":").str[0].map(order)
    out = out.sort_values(["date", "league", "match", "_m"], kind="stable").drop(columns="_m")
    out["fair_decimal"] = (1 / out["prob"]).round(2)
    out["fair_fraction_approx"] = out["fair_decimal"].map(to_fraction)
    out["prob"] = out["prob"].round(3)
    return out


UK_FRACTIONS = ["1/20", "1/16", "1/14", "1/12", "1/10", "1/9", "1/8", "1/7", "1/6", "1/5", "2/9", "1/4",
                "2/7", "3/10", "1/3", "4/11", "2/5", "4/9", "1/2", "8/15", "4/7", "8/13", "4/6", "8/11", "4/5",
                "5/6", "10/11", "1/1", "11/10", "6/5", "5/4", "11/8", "6/4", "13/8", "7/4", "15/8", "2/1",
                "9/4", "5/2", "11/4", "3/1", "10/3", "7/2", "4/1", "9/2", "5/1", "11/2", "6/1", "13/2", "7/1",
                "15/2", "8/1", "17/2", "9/1", "10/1", "11/1", "12/1", "14/1", "16/1", "18/1", "20/1", "22/1",
                "25/1", "28/1", "33/1", "40/1", "50/1", "66/1", "80/1", "100/1", "125/1", "150/1", "200/1"]
UK_DEC = np.array([float(Fraction(f)) + 1 for f in UK_FRACTIONS])


def to_fraction(dec):
    """Nearest standard UK fraction to a decimal price (fair prices rarely land exactly on one)."""
    if not np.isfinite(dec) or dec <= 1:
        return ""
    frac = UK_FRACTIONS[int(np.argmin(np.abs(np.log(UK_DEC) - np.log(dec))))]
    return frac.replace("/", " to ")   # "5 to 4": Excel would turn "5/4" into a date


# ---------------------------------------------------------------- commands
def load(con):
    df = con.execute(DATA_SQL).df()
    df["season"] = df["season"].astype(str)
    return df


# ---------------------------------------------------------------- blend with the market
BLEND_GRID = [round(x * 0.05, 2) for x in range(21)]   # 0 = trust the market only, 1 = the model only
MARKET_OPEN_SQL = """
WITH o AS (
    SELECT match_id, market, selection, price,
           CASE WHEN bookmaker = 'pinnacle' THEN 1 ELSE 2 END AS pref
    FROM odds
    WHERE timing = 'opening' AND bookmaker IN ('pinnacle', 'market_avg')
),
b AS (SELECT * FROM o QUALIFY pref = MIN(pref) OVER (PARTITION BY match_id, market))
SELECT match_id,
       MAX(1 / price) FILTER (WHERE market = 'result' AND selection = 'home')          AS ih,
       MAX(1 / price) FILTER (WHERE market = 'result' AND selection = 'draw')          AS id,
       MAX(1 / price) FILTER (WHERE market = 'result' AND selection = 'away')          AS ia,
       MAX(1 / price) FILTER (WHERE market = 'over_under_2_5' AND selection = 'over')  AS io,
       MAX(1 / price) FILTER (WHERE market = 'over_under_2_5' AND selection = 'under') AS iu
FROM b GROUP BY match_id
"""


def market_fair(ih, id_, ia, io, iu):
    """Implied chances with the bookie's margin taken out."""
    t = ih + id_ + ia
    return ih / t, id_ / t, ia / t, io / (io + iu)


def logloss(p, y):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def tune_blend(rated, con):
    """How much to trust the model vs the pre-match market, for match result and over/under 2.5.
    Chosen on 2015/16-2022/23, reported on 2023/24-now."""
    mk = con.execute(MARKET_OPEN_SQL).df()
    d = rated[rated["trusted"]].merge(mk, on="match_id").dropna(
        subset=["home_goals", "away_goals", "exp_h_goals", "exp_a_goals", "ih", "id", "ia", "io", "iu"])
    mh, md, ma, mo = market_fair(d["ih"], d["id"], d["ia"], d["io"], d["iu"])
    ph, pa = pmf(d["exp_h_goals"].to_numpy(float), 0), pmf(d["exp_a_goals"].to_numpy(float), 0)
    po = p_over(total_pmf(ph, pa), 2.5)
    hw, dr, aw = compare(ph, pa)
    y_over = (d["home_goals"] + d["away_goals"] > 2.5).to_numpy(float)
    res = np.where(d["home_goals"] > d["away_goals"], 0, np.where(d["home_goals"] == d["away_goals"], 1, 2))
    disc = (d["season"] <= LAST_DISCOVER_SEASON).to_numpy()

    def loss_ou(w, mask):
        return logloss(w * po[mask] + (1 - w) * mo.to_numpy()[mask], y_over[mask])

    def loss_1x2(w, mask):
        probs = np.vstack([w * hw + (1 - w) * mh.to_numpy(), w * dr + (1 - w) * md.to_numpy(),
                           w * aw + (1 - w) * ma.to_numpy()]).T[mask]
        return float(-np.mean(np.log(np.clip(probs[np.arange(mask.sum()), res[mask]], 1e-6, None))))

    w_ou = min(BLEND_GRID, key=lambda w: loss_ou(w, disc))
    w_1x2 = min(BLEND_GRID, key=lambda w: loss_1x2(w, disc))
    conf = ~disc
    rows = [("Over/under 2.5", int(conf.sum()), loss_ou(1, conf), loss_ou(0, conf), loss_ou(w_ou, conf), w_ou),
            ("Match result", int(conf.sum()), loss_1x2(1, conf), loss_1x2(0, conf), loss_1x2(w_1x2, conf), w_1x2)]
    return {"ou": w_ou, "1x2": w_1x2}, pd.DataFrame(
        rows, columns=["market", "games", "model_only", "market_only", "blend", "model_weight"])


def backtest(con):
    df = load(con)
    print(f"Tuning rating speeds on 2015/16-2022/23 ({len(df):,} matches, {len(ALPHA_GRID)} speeds)...")
    alphas, shrinks, rated = tune(df)
    print("Chosen speed per stat (share of the way each game moves a rating): "
          + ", ".join(f"{s} {a}" for s, a in alphas.items()))
    print("Chosen shrink per stat (how much of a team's difference from average to trust): "
          + ", ".join(f"{s} {w}" for s, w in shrinks.items()))
    rated = apply_shrink(rated, shrinks)
    disp = estimate_dispersion(rated)
    con.register("alpha_df", pd.DataFrame([(s, alphas[s], shrinks[s]) for s in STATS],
                                          columns=["stat", "speed", "shrink"]))
    con.execute("CREATE OR REPLACE TABLE team_model_settings AS SELECT * FROM alpha_df")

    keep = ["match_id", "match_date", "season", "league_name", "trusted"] + \
           [c for c in rated.columns if c.startswith("exp_")]
    con.register("pred_df", rated[keep])
    con.execute("CREATE OR REPLACE TABLE team_model_predictions AS SELECT * FROM pred_df")
    con.register("disp_df", disp)
    con.execute("CREATE OR REPLACE TABLE team_model_dispersion AS SELECT * FROM disp_df")

    test = rated[rated["trusted"] & (rated["season"] > LAST_DISCOVER_SEASON)]
    kmap = {s: dict(zip(g["league_name"], g["k"])) for s, g in disp.groupby("stat")}
    checks = [("goals", "total", 2.5), ("goals", "btts", None), ("ht_goals", "total", 0.5),
              ("corners", "total", 9.5), ("cards", "total", 3.5), ("sot", "total", 8.5),
              ("saves", "home", 2.5)]
    print("\nCALIBRATION on 2023/24-now (seasons the tuning never saw).")
    print("When the model gives a chance, how often did it really happen?")
    print("A good model has 'model said' close to 'happened' in every band.")
    print("'beats league average' = the team ratings add real information (Brier score, lower is better).\n")
    summary = []
    for s, kind, line in checks:
        hc, ac, dist = STATS[s]
        d = test.dropna(subset=[hc, ac, f"exp_h_{s}", f"exp_a_{s}"])
        if d.empty:
            continue
        k = d["league_name"].map(kmap.get(s, {})).fillna(0.0).to_numpy() if dist == "nb" else np.zeros(len(d))
        ph = pmf(d[f"exp_h_{s}"].to_numpy(float), k)
        pa = pmf(d[f"exp_a_{s}"].to_numpy(float), k)
        if kind == "total":
            pred = p_over(total_pmf(ph, pa), line)
            actual = (d[hc] + d[ac] > line).to_numpy()
            label = f"{NICE[s]} over {line}"
        elif kind == "home":
            pred = p_over(ph, line)
            actual = (d[hc] > line).to_numpy()
            label = f"{NICE[s]} home keeper over {line}"
        else:
            pred = (1 - ph[:, 0]) * (1 - pa[:, 0])
            actual = ((d[hc] > 0) & (d[ac] > 0)).to_numpy()
            label = "Both teams to score"
        league_rate = pd.Series(actual, index=d.index).groupby(d["league_name"]).transform("mean").to_numpy()
        brier_model = np.mean((pred - actual) ** 2)
        brier_league = np.mean((league_rate - actual) ** 2)
        bands = pd.cut(pred, [0, .2, .3, .4, .5, .6, .7, .8, 1.0])
        t = pd.DataFrame({"band": bands, "pred": pred, "act": actual}).groupby("band", observed=True).agg(
            games=("act", "size"), model_said=("pred", "mean"), happened=("act", "mean"))
        t = t[t["games"] >= 50].round(3)
        print(f"--- {label}  ({len(d):,} games) ---")
        print(t.to_string())
        better = "yes" if brier_model < brier_league else "no"
        print(f"beats league average: {better}  (model {brier_model:.4f} vs league average {brier_league:.4f})\n")
        avg_gap = float(np.average((t["model_said"] - t["happened"]).abs(), weights=t["games"])) if not t.empty else np.nan
        summary.append((label, len(d), better, round(avg_gap * 100, 1)))

    print("SUMMARY (avg gap = average distance between 'model said' and 'happened', in points,")
    print("weighted by games in each band; 3 or less is well calibrated)")
    print(pd.DataFrame(summary, columns=["market", "games", "beats league avg", "avg gap"]).to_string(index=False))
    calibrated = all(np.isnan(w) or w <= 3 for _, _, _, w in summary)
    weak = [m for m, _, b, _ in summary if b != "yes"]
    con.register("chk_df", pd.DataFrame(summary, columns=["market", "games", "beats_league_avg", "avg_gap"]))
    con.execute("CREATE OR REPLACE TABLE team_model_checks AS SELECT * FROM chk_df")
    if calibrated and not weak:
        print("\nPhase 4a calibration gate: PASSED")
    elif calibrated:
        print("\nPhase 4a calibration gate: PASSED, with a warning. Well calibrated everywhere, but the model")
        print("is no better than the league average for: " + ", ".join(weak) + ".")
        print("Those lines are marked 'league-average quality' in the price sheet: don't hunt value there.")
    else:
        print("\nPhase 4a calibration gate: not yet (see the bands above)")

    print("\nBLEND WITH THE MARKET (match result and over/under 2.5)")
    print("Surprise score (log loss) on 2023/24-now, lower is better. model_weight = share of the final")
    print("chance that comes from the model; the rest comes from the pre-match bookie price (margin removed).")
    weights, blend_table = tune_blend(rated, con)
    print(blend_table.round(4).to_string(index=False))
    con.register("blend_df", pd.DataFrame(list(weights.items()), columns=["market", "model_weight"]))
    con.execute("CREATE OR REPLACE TABLE team_model_blend AS SELECT * FROM blend_df")


# Bookie prices in fixtures.csv. code: (name, prefix for home/draw/away columns, prefix for over/under 2.5)
BOOKIES = {
    "WH": ("William Hill", "WH", None), "VC": ("BetVictor", "VC", None), "BW": ("Bet&Win", "BW", None),
    "IW": ("Interwetten", "IW", None), "BF": ("Betfair Sportsbook", "BF", None),
    "BFE": ("Betfair Exchange", "BFE", "BFE"), "B365": ("Bet365", "B365", "B365"),
    "LB": ("Ladbrokes", "LB", None), "PS": ("Pinnacle", "PS", "P"), "1XB": ("1xBet", "1XB", None),
}
ALLOWED_FILE = ROOT / "data" / "allowed_bookies.txt"
DEFAULT_ALLOWED = ["WH", "VC", "BW", "IW", "BF", "BFE"]
EXCHANGE_COMMISSION = 0.05   # Betfair Exchange takes a cut of winnings (assumption: 5% standard rate)


def allowed_bookies():
    """Codes from data/allowed_bookies.txt (one per line). Created with the defaults if missing."""
    if not ALLOWED_FILE.exists():
        ALLOWED_FILE.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# Bookies the price sheet may use for 'best price'. One code per line; # = ignored.",
                 "# Left out on purpose: B365 (Bet365), LB (Ladbrokes), Coral (not in the data),",
                 "#   PS (Pinnacle: not open to UK customers, assumption), 1XB (1xBet: no UK licence, assumption).",
                 "# Codes available: " + ", ".join(f"{c} = {v[0]}" for c, v in BOOKIES.items())]
        lines += [f"{c}    # {BOOKIES[c][0]}" for c in DEFAULT_ALLOWED]
        ALLOWED_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    codes = []
    for line in ALLOWED_FILE.read_text(encoding="utf-8").splitlines():
        code = line.split("#")[0].strip().upper()
        if code in BOOKIES:
            codes.append(code)
    return codes


def best_prices(fx, prices):
    """Best price among your allowed bookies, for match result and over/under 2.5 rows.
    Returns (prices list, bookie-name list); blank where no allowed bookie has a price."""
    allowed = allowed_bookies()
    lookup = {}
    for _, r in fx.iterrows():
        m = f'{r["home_team"]} v {r["away_team"]}'
        for code in allowed:
            name, rp, op = BOOKIES[code]
            cols = {"home": f"{rp}H", "draw": f"{rp}D", "away": f"{rp}A"}
            if op:
                cols.update({"over 2.5": f"{op}>2.5", "under 2.5": f"{op}<2.5"})
            for key, c in cols.items():
                v = pd.to_numeric(r.get(c), errors="coerce")
                if pd.isna(v) or v <= 1:
                    continue
                if code == "BFE":
                    v = 1 + (v - 1) * (1 - EXCHANGE_COMMISSION)   # what you really get after commission
                if v > lookup.get((m, key), (0, ""))[0]:
                    lookup[(m, key)] = (round(float(v), 3), name)
    best, who = [], []
    for _, r in prices.iterrows():
        key = None
        home, away = r["match"].split(" v ", 1)
        if r["market"] == "Match result":
            key = "draw" if r["selection"] == "Draw" else ("home" if r["selection"] == home else "away")
        elif r["market"] == "Goals total" and r["selection"] in ("over 2.5", "under 2.5"):
            key = r["selection"]
        v, name = lookup.get((r["match"], key), (np.nan, "")) if key else (np.nan, "")
        best.append(v)
        who.append(name)
    return best, who


def poisson_cdf(k, mu):
    return sum(np.exp(-mu) * mu ** j / math.factorial(j) for j in range(k + 1))


def total_for_over(p_over_target):
    """Expected total goals that gives this chance of over 2.5 (Poisson), found by halving the gap."""
    lo, hi = 0.05, 10.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if 1 - poisson_cdf(2, mid) < p_over_target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


FX_1X2 = [("PSH", "PSD", "PSA"), ("AvgH", "AvgD", "AvgA"), ("B365H", "B365D", "B365A")]
FX_OU = [("P>2.5", "P<2.5"), ("Avg>2.5", "Avg<2.5"), ("B365>2.5", "B365<2.5")]


def fixture_market(fx):
    """Pre-match fair chances from fixtures.csv (Pinnacle, else average, else Bet365)."""
    out = pd.DataFrame(index=fx.index, columns=["m_home", "m_draw", "m_away", "m_over"], dtype=float)
    for i, r in fx.iterrows():
        for h, d, a in FX_1X2:
            v = [pd.to_numeric(r.get(c), errors="coerce") for c in (h, d, a)]
            if all(pd.notna(x) and x > 1 for x in v):
                inv = [1 / x for x in v]
                out.loc[i, ["m_home", "m_draw", "m_away"]] = [x / sum(inv) for x in inv]
                break
        for o, u in FX_OU:
            v = [pd.to_numeric(r.get(c), errors="coerce") for c in (o, u)]
            if all(pd.notna(x) and x > 1 for x in v):
                out.loc[i, "m_over"] = (1 / v[0]) / (1 / v[0] + 1 / v[1])
                break
    return out


def blend_result_rows(prices, fx, mfx, w):
    """Mix the model's home/draw/away chances with the market's, then recompute fair prices."""
    prices = prices.copy()
    prices["note"] = prices["note"].astype(object)
    for i, r in fx.iterrows():
        m = f'{r["home_team"]} v {r["away_team"]}'
        if pd.isna(mfx.loc[i, "m_home"]):
            continue
        rows = prices[(prices["match"] == m) & (prices["market"] == "Match result")]
        for idx, row in rows.iterrows():
            mk = mfx.loc[i, "m_draw"] if row["selection"] == "Draw" else \
                (mfx.loc[i, "m_home"] if row["selection"] == r["home_team"] else mfx.loc[i, "m_away"])
            prices.at[idx, "prob"] = round(w * row["prob"] + (1 - w) * mk, 3)
            prices.at[idx, "note"] = f"blended with market (model weight {w:.2f})"
        idxs = rows.index
        prices.loc[idxs, "fair_decimal"] = (1 / prices.loc[idxs, "prob"].astype(float)).round(2)
        prices.loc[idxs, "fair_fraction_approx"] = prices.loc[idxs, "fair_decimal"].map(to_fraction)
    return prices


def read_fixture_file(path):
    try:
        fx = pd.read_csv(path, encoding="utf-8-sig", dtype=str)
    except UnicodeDecodeError:
        fx = pd.read_csv(path, encoding="latin-1", dtype=str)
    # strip any hidden characters in front of a column name (e.g. a byte-order mark before 'Div')
    fx.columns = [re.sub(r"^[^A-Za-z0-9]+", "", str(c).strip()) for c in fx.columns]
    if "Div" not in fx.columns:
        print(f"{path.name} has unexpected columns: {list(fx.columns)[:8]}. Send this line to Claude.")
        sys.exit(1)
    return fx


def sheet(con):
    """Upcoming games from football-data's fixtures.csv, plus any it hasn't published yet from OddsPapi."""
    parts = []
    today = pd.Timestamp.now().normalize()
    for path, src in ((FIXTURES, "football-data"), (FIXTURES_ODDSPAPI, "OddsPapi")):
        if path.exists():
            f = read_fixture_file(path)
            f["fixture_source"] = src
            d = pd.to_datetime(f["Date"], dayfirst=True, errors="coerce")
            parts.append(f[d >= today])
    if not parts:
        print("No fixtures yet. Run: python src/download_football_data.py --refresh-current "
              "(or python src/fetch_paddy.py fixtures)")
        sys.exit(1)
    fx = pd.concat(parts, ignore_index=True)
    fx = fx.drop_duplicates(["Div", "HomeTeam", "AwayTeam"], keep="first").reset_index(drop=True)
    print("Upcoming games by source: " + ", ".join(f"{k} {v}" for k, v in fx["fixture_source"].value_counts().items()))
    leagues = con.execute("SELECT div, league_name, country FROM leagues").df()
    fx = fx.rename(columns={"Div": "div", "HomeTeam": "home_team", "AwayTeam": "away_team"})
    fx = fx.merge(leagues, on="div", how="inner")
    fx["match_date"] = pd.to_datetime(fx["Date"], dayfirst=True, errors="coerce").dt.date
    if fx.empty:
        print("No upcoming games in the model's leagues yet. football-data usually posts the weekend on Thu/Fri; "
              "or run: python src/fetch_paddy.py fixtures")
        sys.exit(0)

    df = load(con)
    try:
        settings = con.execute("SELECT stat, speed, shrink FROM team_model_settings").fetchall()
        alphas = {s: a for s, a, _ in settings}
        shrinks = {s: w for s, _, w in settings}
    except duckdb.Error:
        print("Run  python src/team_model.py backtest  first (it chooses the rating speeds).")
        sys.exit(1)
    rated, state = run_ratings(df, alphas)
    disp = estimate_dispersion(apply_shrink(rated, shrinks))
    kmap = {s: dict(zip(g["league_name"], g["k"])) for s, g in disp.groupby("stat")}
    att, dfn, games, lg = state["att"], state["dfn"], state["games"], state["lg"]

    unknown = []
    for s in STATS:
        eh, ea = [], []
        for _, r in fx.iterrows():
            hk, ak = (r["country"], r["home_team"]), (r["country"], r["away_team"])
            lh, la = lg.get((r["div"], s), [np.nan, np.nan])
            ok = (games.get(hk, 0) >= MIN_GAMES and games.get(ak, 0) >= MIN_GAMES
                  and state["last_div"].get(hk) == r["div"] and state["last_div"].get(ak) == r["div"])
            if not ok:
                unknown.append(f'{r["home_team"]} v {r["away_team"]}')
            w = shrinks.get(s, 1.0)
            eh.append(lh * (att.get((hk, s), 1.0) * dfn.get((ak, s), 1.0)) ** w if ok else np.nan)
            ea.append(la * (att.get((ak, s), 1.0) * dfn.get((hk, s), 1.0)) ** w if ok else np.nan)
        fx[f"exp_h_{s}"], fx[f"exp_a_{s}"] = eh, ea

    # ---- blend goals and match result with the pre-match market price, where fixtures.csv has one
    try:
        bw = dict(con.execute("SELECT market, model_weight FROM team_model_blend").fetchall())
    except duckdb.Error:
        bw = {}
    mfx = fixture_market(fx)
    blended = np.zeros(len(fx), dtype=bool)
    for i in range(len(fx)):
        eh, ea, mo = fx["exp_h_goals"].iat[i], fx["exp_a_goals"].iat[i], mfx["m_over"].iat[i]
        if "ou" in bw and not (np.isnan(eh) or np.isnan(ea) or np.isnan(mo)):
            p_model = 1 - poisson_cdf(2, eh + ea)
            target = bw["ou"] * p_model + (1 - bw["ou"]) * mo
            scale = total_for_over(target) / (eh + ea)
            for c in ("exp_h_goals", "exp_a_goals", "exp_h_ht_goals", "exp_a_ht_goals"):
                fx.iloc[i, fx.columns.get_loc(c)] = fx[c].iat[i] * scale
            blended[i] = True

    prices = market_rows(fx, kmap)
    if "1x2" in bw:
        prices = blend_result_rows(prices, fx, mfx, bw["1x2"])
    goal_rows = prices["market"].isin(["Goals total", "Correct score", "Handicap", "First-half goals total",
                                       "Both teams to score"])
    bl_matches = set(fx.loc[blended, "home_team"] + " v " + fx.loc[blended, "away_team"])
    prices["note"] = prices["note"].astype(object)
    prices.loc[goal_rows & prices["match"].isin(bl_matches) & prices["note"].isna(), "note"] = \
        f"goals blended with market (model weight {bw.get('ou', 1):.2f})"
    try:
        weak = {m for m, b in con.execute("SELECT market, beats_league_avg FROM team_model_checks").fetchall() if b != "yes"}
    except duckdb.Error:
        weak = set()
    if "Both teams to score" in weak:
        prices["note"] = prices["note"].astype(object)
        prices.loc[prices["market"] == "Both teams to score", "note"] = "league-average quality: don't hunt value here"
    prices["best_decimal"], prices["best_bookie"] = best_prices(fx, prices)
    prices["paddy_decimal"] = ""
    prices["value?"] = ""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "price_sheet.csv"
    prices.to_csv(path, index=False)
    games_n = prices["match"].nunique()
    print(f"Fair prices for {games_n} games, {len(prices):,} lines -> {path.relative_to(ROOT)}")
    print("Open it in Excel. Type Paddy Power's decimal price in 'paddy_decimal'.")
    print("A line is value if Paddy's price is HIGHER than 'fair_decimal'.")
    if unknown:
        print(f"\nSkipped (a team has fewer than {MIN_GAMES} games in the data): "
              + ", ".join(sorted(set(unknown))[:15]))
    print("\nExample, first game:")
    first = prices[prices["match"] == prices["match"].iloc[0]]
    print(first[["market", "selection", "prob", "fair_decimal", "fair_fraction_approx", "note"]].astype(object).fillna("").head(24).to_string(index=False))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["backtest", "sheet"])
    args = p.parse_args()
    con = duckdb.connect(str(DB_PATH))
    backtest(con) if args.command == "backtest" else sheet(con)
    con.close()


if __name__ == "__main__":
    main()
