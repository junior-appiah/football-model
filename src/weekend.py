"""The weekend's bets, ready to put on slips: Likely, Value and Long shots, in kick-off order.

  python src/weekend.py                     today and tomorrow
  python src/weekend.py 2026-11-28 2026-11-29

Run it after 'python src/week.py before' (it reads the price sheet with Paddy's prices filled in).
Uses 0 requests. Also saved to data/output/weekend_bets.txt.

  Likely     chance 75%+ and price 1.10+, one per game, the 10 most likely each day.
             Usually slightly below fair: you pay for safety, not edge.
  Value      Paddy's price beats fair by 2-20%, price under 6, one per game (biggest edge).
  Long shots the same, price 6 or more.
Left out: 'suspect' edges over 20% (won 1 in 20 last time), correct scores, 'most corners'
(unproven), handicaps, and markets the model marks as league-average quality.
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_trade as pt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "output" / "weekend_bets.txt"
FIXTURE_FILES = [ROOT / "data" / "raw" / "fixtures.csv", ROOT / "data" / "raw" / "fixtures_oddspapi.csv"]
SKIP_MARKETS = ("Correct score", "Most corners", "Handicap", "Most cards")
LIKELY_MIN_CHANCE, LIKELY_MIN_PRICE, LIKELY_PER_DAY = 0.75, 1.10, 10
VALUE_EDGE = (0.02, 0.20)
LONG_SHOT_PRICE = 6.0
STAKE = {"likely": 0.50, "value": 0.50, "long": 0.25}


def kickoff_times():
    times = {}
    for f in FIXTURE_FILES:
        if not f.exists():
            continue
        fx = pd.read_csv(f, dtype=str, encoding="utf-8-sig")
        fx.columns = [str(c).strip().lstrip("﻿") for c in fx.columns]
        if not {"Date", "HomeTeam", "AwayTeam"} <= set(fx.columns):
            continue
        d = pt.uk_date(fx["Date"])
        for day, h, a, t in zip(d, fx["HomeTeam"], fx["AwayTeam"], fx.get("Time", pd.Series([""] * len(fx)))):
            times.setdefault((day, f"{h} v {a}"), str(t) if isinstance(t, str) else "")
    return times


def label(market, selection):
    s = str(selection)
    if market.startswith("Corners: "):
        return f"{market[9:]} corners {s}"
    if market == "Corners total":
        return f"corners {s} (total)"
    if market == "First-half goals total":
        return f"first half {s} goals"
    if market == "Goals total":
        return f"{s} goals"
    if market == "Match result":
        return "draw" if s.lower() == "draw" else f"{s} to win"
    if market.startswith("Cards"):
        return f"cards {s}" if market == "Cards total" else f"{market[7:]} cards {s}"
    return f"{market}: {s}"


def one_per_game(d, by, ascending=False):
    return d.sort_values(by, ascending=ascending).drop_duplicates("match")


def show(rows, start, out):
    if rows.empty:
        out.append("  none")
        return start
    rows = rows.assign(_t=rows["time"].replace("", "99:99")).sort_values(["_t", "match"]) \
        .drop(columns="_t").reset_index(drop=True)
    rows.insert(0, "#", range(start, start + len(rows)))
    out.append(rows.to_string(index=False))
    return start + len(rows)


def fold(rows, n):
    r = rows.head(n)
    return r, float(np.prod(r["price"])), float(np.prod(r["p"]))


def main():
    args = sys.argv[1:]
    if args:
        days = args
    else:
        today = datetime.now()
        days = [today.strftime("%Y-%m-%d"), (today + timedelta(days=1)).strftime("%Y-%m-%d")]
    if not pt.SHEET.exists():
        print("No price sheet yet. Run first: python src/week.py before")
        return
    sh = pd.read_csv(pt.SHEET, dtype={"date": str})
    sh["paddy_decimal"] = pd.to_numeric(sh["paddy_decimal"], errors="coerce")
    if sh["paddy_decimal"].gt(1).sum() == 0:
        sh, _, _ = pt.fill_from_text(sh)
    sh = pt.apply_blend(sh)
    sh["date"] = pt.uk_date(sh["date"])
    d = sh[sh["date"].isin(days) & (sh["paddy_decimal"] > 1) & sh["prob"].notna()].copy()
    weak = d["note"].fillna("").str.contains("league-average quality")
    d = d[~weak & ~d["market"].str.startswith(SKIP_MARKETS)]
    if d.empty:
        print(f"No priced games on {', '.join(days)}. Run 'python src/week.py before' first.")
        return
    times = kickoff_times()
    d["time"] = [times.get((a, b), "") for a, b in zip(d["date"], d["match"])]
    d["price"] = d["paddy_decimal"].round(2)
    d["p"] = d["prob"].astype(float)
    d["chance"] = (d["p"] * 100).round(0).astype(int).astype(str) + "%"
    d["min_price"] = (1 / d["p"]).round(2)
    d["edge"] = (d["price"] * d["p"] - 1).round(3)
    d["edge_%"] = (d["edge"] * 100).round(1)
    d["bet"] = [label(m, s) for m, s in zip(d["market"], d["selection"])]
    cols = ["time", "league", "match", "bet", "price", "min_price", "chance", "edge_%"]

    out = []
    for day in days:
        g = d[d["date"] == day]
        if g.empty:
            continue
        name = datetime.strptime(day, "%Y-%m-%d").strftime("%A %d %b")
        likely = g[(g["p"] >= LIKELY_MIN_CHANCE) & (g["price"] >= LIKELY_MIN_PRICE)]
        likely = one_per_game(likely, "p").head(LIKELY_PER_DAY)
        val = g[g["edge"].between(*VALUE_EDGE)]
        value = one_per_game(val[val["price"] < LONG_SHOT_PRICE], "edge")
        longs = one_per_game(val[val["price"] >= LONG_SHOT_PRICE], "edge").head(8)

        out.append(f"\n{'=' * 22} {name.upper()} {'=' * 22}")
        n = 1
        out.append("\nLIKELY (high chance, small price; slightly below fair = paying for safety)")
        n = show(likely[cols].drop(columns="edge_%"), n, out)
        out.append(f"\nVALUE (Paddy beats fair by 2-20%; only bet at min_price or above), {len(value)} games")
        n = show(value[cols], n, out)
        out.append("\nLONG SHOTS (value at big prices; small chance)")
        show(longs[cols], n, out)

        out.append("\nSUGGESTED SLIPS")
        for nm, rows, k, stake in (("Likely 4-fold", likely.sort_values("p", ascending=False), 4, STAKE["likely"]),
                                   ("Value double", value.sort_values("p", ascending=False), 2, STAKE["value"]),
                                   ("Value 4-fold", value.sort_values("p", ascending=False), 4, STAKE["value"] / 2)):
            if len(rows) < k:
                continue
            r, price, p = fold(rows, k)
            legs = " + ".join(f"{m.split(' v ')[0]}: {b}" for m, b in zip(r["match"], r["bet"]))
            odds = f" (1 in {1 / p:.0f})" if p < 0.5 else ""
            out.append(f"  {nm}: {legs}\n    price {price:.2f}, chance {p:.0%}{odds}, "
                       f"stake £{stake:.2f} -> returns £{stake * price:.2f}; worst case -£{stake:.2f}")
        for _, r in longs.sort_values("edge", ascending=False).head(2).iterrows():
            out.append(f"  Long-shot single: {r['match']}: {r['bet']} @ {r['price']}, chance {r['chance']}, "
                       f"stake £{STAKE['long']:.2f} -> returns £{STAKE['long'] * r['price']:.2f}")

    text = "\n".join(out)
    print(text)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"\nSaved -> data/output/weekend_bets.txt. Requests used: 0")


if __name__ == "__main__":
    main()
