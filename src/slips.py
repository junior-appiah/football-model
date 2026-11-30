"""Track accumulators ("folds"): the real slips you placed and paper (pretend) slips for research.

  python src/slips.py            show every slip: legs won / lost / still to play, and profit
  python src/slips.py report     same as above

Slips live in data/slips.csv, one row per leg:
  slip_id, slip_name, real (yes/no), stake, date (YYYY-MM-DD), match, market, selection, price
'match', 'market' and 'selection' are written exactly as on the price sheet, so results come
straight from the match database (no typing results in). A void leg counts as price 1.00, like a bookie.
"""
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_trade as pt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SLIPS = ROOT / "data" / "slips.csv"


def leg_results(legs):
    con = duckdb.connect(str(pt.DB_PATH), read_only=True)
    res = con.execute(pt.RESULT_SQL).df()
    con.close()
    res["match_date"] = pd.to_datetime(res["match_date"]).dt.normalize()
    by_teams = {k: g for k, g in res.groupby(["home_team", "away_team"])}
    out = []
    for _, leg in legs.iterrows():
        home, away = leg["match"].split(" v ", 1)
        g = by_teams.get((home, away))
        status = "to play"
        if g is not None:
            g = g[(g["match_date"] - pd.Timestamp(leg["date"])).abs() <= pd.Timedelta(days=1)]
            if not g.empty:
                won = pt.outcome(leg, g.iloc[0])
                status = "void" if won is None else ("won" if won else "lost")
        out.append(status)
    return out


def report():
    if not SLIPS.exists():
        print("No slips yet (data/slips.csv).")
        return
    legs = pd.read_csv(SLIPS, dtype={"date": str, "slip_id": str})
    legs["status"] = leg_results(legs)
    rows = []
    for sid, g in legs.groupby("slip_id", sort=False):
        price = float(np.prod(np.where(g["status"] == "void", 1.0, g["price"])))
        stake = float(g["stake"].iloc[0])
        if (g["status"] == "lost").any():
            state, profit = "LOST", -stake
        elif (g["status"] == "to play").any():
            state, profit = "open", np.nan
        else:
            state, profit = "WON", round(stake * (price - 1), 2)
        rows.append({"slip": sid, "name": g["slip_name"].iloc[0], "real": g["real"].iloc[0], "legs": len(g),
                     "won": int((g["status"] == "won").sum()), "lost": int((g["status"] == "lost").sum()),
                     "to_play": int((g["status"] == "to play").sum()), "stake": stake,
                     "odds": f"{price - 1:,.1f}/1", "returns_if_won": round(stake * price, 2),
                     "state": state, "profit": profit})
    t = pd.DataFrame(rows)
    pd.set_option("display.width", 220, "display.max_columns", 20)
    for real, label in (("yes", "REAL MONEY"), ("no", "PAPER (pretend money, for research)")):
        part = t[t["real"] == real]
        if part.empty:
            continue
        print(f"\n{label}")
        print(part.drop(columns=["real"]).to_string(index=False))
        settled = part[part["state"] != "open"]
        print(f"  staked £{part['stake'].sum():.2f}; settled profit £{settled['profit'].sum():+.2f} "
              f"({len(settled)} settled, {int((part['state'] == 'open').sum())} still open)")
    lost_by_one = [r for r in rows if r["state"] == "LOST" and r["lost"] == 1]
    if lost_by_one:
        print("\nLost by just one leg: " + ", ".join(f"{r['slip']} ({r['name']})" for r in lost_by_one))
    u = legs.drop_duplicates(["date", "match", "market", "selection"]).sort_values(["date", "match"])
    print("\nEvery leg (once each):")
    print(u[["date", "match", "market", "selection", "status"]].to_string(index=False))


if __name__ == "__main__":
    report()
