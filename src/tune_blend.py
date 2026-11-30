"""How much should we trust the model vs Paddy on corners and first-half goals?

  python src/tune_blend.py

Uses EVERY line the model priced AND Paddy priced (not just the ones we picked), now that the
results are in. For each market family it tries mixing the two:
    chance = w x model + (1 - w) x Paddy (margin removed)
and keeps the w that would have predicted the results best (lowest log loss = least surprised).
w = 1 means trust the model fully, w = 0 means just copy Paddy.

Each run also saves this week's sheet + Paddy prices to data/history/, so the answer gets
better every week. Result -> data/market_blend.csv, which paper_trade.py add uses for picks.
"""
import shutil
import sys
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_trade as pt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HIST = ROOT / "data" / "history"
BLEND = ROOT / "data" / "market_blend.csv"
MIN_LINES = 300          # fewer settled lines than this -> keep the old weight
GRID = np.round(np.arange(0, 1.0001, 0.05), 2)


def family(market):
    if market.startswith("Corners") or market == "Most corners":
        return "Corners"
    if market == "First-half goals total":
        return "First-half goals"
    if market.startswith("Cards") or market == "Most cards":
        return "Cards"
    return None


def paddy_fair(d):
    """Paddy's implied chance with its margin removed. Over/under pairs and 3-way 'most' markets are
    scaled to add up to 1; a line without its partner uses the family's typical margin."""
    d = d.copy()
    d["implied"] = 1 / d["paddy_decimal"]
    d["line"] = d["selection"].str.extract(r"([\d.]+)$")[0].fillna("")
    d["grp"] = d["match"] + "|" + d["market"] + "|" + np.where(d["market"].str.startswith("Most"), "", d["line"])
    size = d.groupby("grp")["implied"].transform("size")
    total = d.groupby("grp")["implied"].transform("sum")
    need = np.where(d["market"].str.startswith("Most"), 3, 2)
    full = (size == need) & (total > 1)
    d["fam"] = d["market"].map(family)
    typical = (total[full] / 1).groupby(d.loc[full, "fam"]).median()
    over = d["fam"].map(typical).fillna(1.06)
    return np.where(full, d["implied"] / total, d["implied"] / over).clip(0.001, 0.999)


def archive():
    """Save this week's sheet + fetched Paddy prices (once per sheet)."""
    if not (pt.SHEET.exists() and pt.PRICES_AUTO.exists()):
        return
    HIST.mkdir(parents=True, exist_ok=True)
    first = pd.read_csv(pt.SHEET, dtype={"date": str}, usecols=["date"])["date"].iloc[0]
    tag = pd.to_datetime(pt.uk_date(pd.Series([first])).iloc[0]).strftime("%Y-%m-%d")
    if not (HIST / f"{tag}_sheet.csv").exists():
        shutil.copy(pt.SHEET, HIST / f"{tag}_sheet.csv")
        shutil.copy(pt.PRICES_AUTO, HIST / f"{tag}_paddy.txt")
        print(f"Saved this week's sheet and Paddy prices to data/history/ ({tag}).")


def load_lines():
    con = duckdb.connect(str(pt.DB_PATH), read_only=True)
    res = con.execute(pt.RESULT_SQL).df()
    con.close()
    res["match_date"] = pd.to_datetime(res["match_date"]).dt.normalize()
    by_teams = {k: g for k, g in res.groupby(["home_team", "away_team"])}
    out = []
    for sheet_file in sorted(HIST.glob("*_sheet.csv")):
        sh = pd.read_csv(sheet_file, dtype={"date": str})
        sh["paddy_decimal"] = np.nan
        sh, _, _ = pt.fill_from_file(sh, Path(str(sheet_file).replace("_sheet.csv", "_paddy.txt")))
        sh = sh[(sh["paddy_decimal"] > 1) & sh["prob"].notna()].copy()
        sh = sh[sh["market"].map(family).notna()]
        if sh.empty:
            continue
        sh["paddy_prob"] = paddy_fair(sh)
        sh["date"] = pt.uk_date(sh["date"])
        won = []
        for _, row in sh.iterrows():
            home, away = row["match"].split(" v ", 1)
            g = by_teams.get((home, away))
            w = None
            if g is not None:
                g = g[(g["match_date"] - pd.Timestamp(row["date"])).abs() <= pd.Timedelta(days=1)]
                if not g.empty:
                    w = pt.outcome(row, g.iloc[0])
            won.append(w)
        sh["won"] = won
        out.append(sh[sh["won"].notna()])
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def logloss(p, y):
    p = np.clip(p, 0.001, 0.999)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def main():
    archive()
    d = load_lines()
    if d.empty:
        print("No settled lines with both a model price and a Paddy price yet.")
        return
    d["won"] = d["won"].astype(float)
    d["fam"] = d["market"].map(family)
    old = pd.read_csv(BLEND) if BLEND.exists() else pd.DataFrame(columns=["family", "model_weight"])
    rows = []
    print("Every line both the model and Paddy priced, now settled:\n")
    for fam, g in d.groupby("fam"):
        losses = {w: logloss(w * g["prob"] + (1 - w) * g["paddy_prob"], g["won"]) for w in GRID}
        best = min(losses, key=losses.get)
        print(f"{fam}: {len(g)} lines, {g['match'].nunique()} games")
        print(f"  model said {g['prob'].mean():.1%}, Paddy said {g['paddy_prob'].mean():.1%}, "
              f"happened {g['won'].mean():.1%}")
        print(f"  surprise score (log loss, lower = better): model {losses[1.0]:.4f}, Paddy {losses[0.0]:.4f}, "
              f"best mix {losses[best]:.4f} at model weight {best:.2f}")
        if len(g) < MIN_LINES:
            prev = old.loc[old["family"] == fam, "model_weight"]
            keep = float(prev.iloc[0]) if len(prev) else 1.0
            print(f"  only {len(g)} lines (< {MIN_LINES}): keeping model weight {keep:.2f} for now")
            best = keep
        rows.append({"family": fam, "model_weight": best, "lines": len(g),
                     "updated": datetime.now().strftime("%Y-%m-%d")})
    pd.DataFrame(rows).to_csv(BLEND, index=False)
    print("\nSaved -> data/market_blend.csv. From the next 'week.py before', picks in these markets use the mix,")
    print("so the edges shown are the model's view pulled towards Paddy by that much.")


if __name__ == "__main__":
    main()
