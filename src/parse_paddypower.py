"""Turn a copy-paste of Paddy Power's 'My Bets > Settled' page into the bet-log CSVs.

How the paste is laid out (each slip, top to bottom):
  header line      e.g. "Treble (x1)", "Bet Builder (3 events - 5 legs)", "Accumulator (x1)"
  total odds       e.g. "496.25/1"
  legs             (two layouts, see below)
  "Stake", "£1.00", "Returns" or "Total Cashed Out", "£0.00"
  "Bet ID: O/<account>/<number>"   (sometimes missing on the last slip)

Acca / double / treble legs:      result (W/L/V/P), selection, leg odds, "Market - Home v Away", kick-off
Bet builder legs, per game:       "Home v Away", kick-off, then per leg: result, selection line(s), market, "Super Sub"

Football slips are written to data/bets/my_bets.csv and my_legs.csv.
Horse racing slips are skipped (the model is football only) and listed on screen.

Run from the project folder:
  python src/parse_paddypower.py data/raw/paddypower_paste_2026-11-13.txt
  python src/parse_paddypower.py data/raw/a.txt data/raw/b.txt      (several pastes; duplicates are removed)
"""
import csv
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BETS_DIR = ROOT / "data" / "bets"

HEADER_RE = re.compile(r"^(Single|Double|Treble|Accumulator|Bet Builder|\d+ Folds)\b.*", re.I)
ODDS_RE = re.compile(r"^(\d+(\.\d+)?/\d+|EVS)$", re.I)
KICKOFF_RE = re.compile(r"^\d{1,2}:\d{2} \d{1,2} [A-Za-z]+ \d{4}$")
RESULT_RE = re.compile(r"^[WLVP]$")
MONEY_RE = re.compile(r"^£(\d+(\.\d+)?)$")
GAME_RE = re.compile(r"^(.+) v (.+)$")
RESULT_WORD = {"W": "won", "L": "lost", "V": "void", "P": "placed"}

BET_COLS = ["bet_id", "placed_date", "bookie", "bet_type", "stake", "total_odds",
            "num_legs", "status", "returned", "free_bet", "notes"]
LEG_COLS = ["bet_id", "leg_no", "match_date", "league", "home_team", "away_team",
            "market", "selection", "line", "player_name", "leg_odds", "result", "notes"]


def kickoff_date(text):
    return datetime.strptime(text, "%H:%M %d %B %Y").strftime("%d/%m/%Y")


def classify_market(market_text, selection):
    """Map Paddy Power's market name to our short market code (+ goal line if any)."""
    m = market_text.lower()
    goals = re.search(r"over/under (\d+(\.\d+)?) goals", m)
    if goals:
        return "over_under_goals", goals.group(1)
    if "match odds" in m:
        return "result", ""
    if "both teams to score" in m:
        return "btts", ""
    if "shown a card" in m:
        return "player_card", ""
    if "anytime goalscorer" in m:
        return "player_goal", ""
    if "assist" in m:
        return "player_assist", ""
    if "correct score" in m:
        return "correct_score", ""
    if "half-time/full-time" in m:
        return "ht_ft", ""
    if "qualify" in m:
        return "to_qualify", ""
    return "other", ""


def split_slips(lines):
    """Cut the paste into one list of lines per slip, using the header lines as dividers."""
    slips, current = [], []
    for line in lines:
        if HEADER_RE.match(line) and current:
            slips.append(current)
            current = []
        current.append(line)
    if current:
        slips.append(current)
    return slips


def parse_footer(slip):
    """Return stake, returned, status hint, bet id from the bottom of a slip."""
    stake = returned = 0.0
    cashed_out = False
    bet_id = ""
    for i, line in enumerate(slip):
        if line == "Stake" and i + 1 < len(slip):
            stake = float(MONEY_RE.match(slip[i + 1]).group(1))
        if line in ("Returns", "Total Cashed Out") and i + 1 < len(slip):
            returned = float(MONEY_RE.match(slip[i + 1]).group(1))
            cashed_out = line == "Total Cashed Out"
        if line.startswith("Bet ID:"):
            bet_id = "PP" + line.split("/")[-1].lstrip("0")
    body_end = slip.index("Stake") if "Stake" in slip else len(slip)
    return stake, returned, cashed_out, bet_id, body_end


def parse_acca_legs(body):
    """Layout: result, selection, odds, 'Market - Home v Away', kick-off."""
    legs, i = [], 0
    while i < len(body):
        if RESULT_RE.match(body[i]) and i + 4 < len(body) + 1:
            result, selection, odds, market_game, kickoff = body[i:i + 5]
            market_text, game = market_game.split(" - ", 1)
            home, away = GAME_RE.match(game).groups()
            market, line = classify_market(market_text, selection)
            if market == "over_under_goals":
                selection = selection.split()[0]  # "Over 2.5 Goals" -> "Over"
            legs.append(dict(match_date=kickoff_date(kickoff), home_team=home, away_team=away,
                             market=market, selection=selection, line=line, player_name="",
                             leg_odds=odds, result=RESULT_WORD[result], notes=""))
            i += 5
        else:
            i += 1
    return legs


def parse_builder_legs(body):
    """Layout per game: 'Home v Away', kick-off, then legs of result / selection line(s) / market / 'Super Sub'."""
    legs = []
    home = away = date = None
    i = 0
    while i < len(body):
        line = body[i]
        if i + 1 < len(body) and GAME_RE.match(line) and KICKOFF_RE.match(body[i + 1]):
            home, away = GAME_RE.match(line).groups()
            date = kickoff_date(body[i + 1])
            i += 2
            continue
        if RESULT_RE.match(line):
            j = i + 1
            chunk = []
            while j < len(body) and not RESULT_RE.match(body[j]) and not (
                    j + 1 < len(body) and GAME_RE.match(body[j]) and KICKOFF_RE.match(body[j + 1])):
                chunk.append(body[j])
                j += 1
            super_sub = "Super Sub" in chunk
            chunk = [c for c in chunk if c != "Super Sub"]
            market_text, selection_lines = chunk[-1], chunk[:-1]
            market, goal_line = classify_market(market_text, " ".join(selection_lines))
            player, notes, selection = "", "", " ".join(selection_lines)
            if market.startswith("player_"):
                player = selection_lines[0]
                selection = "Yes"
                if len(selection_lines) > 1:
                    notes = f"Super Sub: bet moved to {selection_lines[1]}"
            elif market == "over_under_goals":
                selection = selection.split()[0]
            legs.append(dict(match_date=date, home_team=home, away_team=away, market=market,
                             selection=selection, line=goal_line, player_name=player,
                             leg_odds="", result=RESULT_WORD[line], notes=notes))
            i = j
            continue
        i += 1
    return legs


def bet_type_from_header(header, legs):
    h = header.lower()
    if h.startswith("bet builder"):
        games = {(l["home_team"], l["away_team"]) for l in legs}
        return "bet_builder" if len(games) == 1 else "multi_builder"
    for word in ("single", "double", "treble"):
        if h.startswith(word):
            return word
    return "acca"


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    bets, legs_out, skipped, seen = [], [], [], set()
    for path in sys.argv[1:]:
        lines = [l.strip() for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
        for n, slip in enumerate(split_slips(lines), start=1):
            header = slip[0]
            stake, returned, cashed_out, bet_id, body_end = parse_footer(slip)
            bet_id = bet_id or f"PP-noid-{Path(path).stem}-{n}"
            if bet_id in seen:
                continue
            seen.add(bet_id)
            if "Each Way" in " ".join(slip) or "Folds" in header:
                skipped.append(f"{bet_id}: {header} (horse racing, £{stake:.2f} stake)")
                continue

            total_odds = slip[1] if ODDS_RE.match(slip[1]) else ""
            body = slip[2:body_end] if total_odds else slip[1:body_end]
            is_builder = header.lower().startswith("bet builder")
            legs = parse_builder_legs(body) if is_builder else parse_acca_legs(body)

            # Check against the leg count in the header, e.g. "(3 events - 5 legs)"
            stated = re.search(r"(\d+) legs", header)
            note = ""
            if stated and int(stated.group(1)) != len(legs):
                note = f"CHECK: header says {stated.group(1)} legs, parsed {len(legs)}"

            results = [l["result"] for l in legs]
            if cashed_out:
                status = "cashed_out"
            elif "lost" in results:
                status = "lost"
            elif results and all(r == "void" for r in results):
                status = "void"
            else:
                status = "won" if returned > 0 else "lost"

            first_kickoff = min(datetime.strptime(l["match_date"], "%d/%m/%Y") for l in legs)
            bets.append(dict(bet_id=bet_id, placed_date=first_kickoff.strftime("%d/%m/%Y"),
                             bookie="Paddy Power", bet_type=bet_type_from_header(header, legs),
                             stake=f"{stake:.2f}", total_odds=total_odds, num_legs=len(legs),
                             status=status, returned=f"{returned:.2f}", free_bet="no",
                             notes=(note + " placed_date = first kick-off").strip()))
            for k, leg in enumerate(legs, start=1):
                legs_out.append(dict(bet_id=bet_id, leg_no=k, league="", **leg))

    BETS_DIR.mkdir(parents=True, exist_ok=True)
    with open(BETS_DIR / "my_bets.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=BET_COLS)
        w.writeheader()
        w.writerows(sorted(bets, key=lambda b: datetime.strptime(b["placed_date"], "%d/%m/%Y")))
    with open(BETS_DIR / "my_legs.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LEG_COLS)
        w.writeheader()
        w.writerows(legs_out)

    print(f"Football: {len(bets)} slips, {len(legs_out)} legs -> data/bets/my_bets.csv, my_legs.csv")
    print(f"Skipped {len(skipped)} horse racing slips:")
    for s in skipped:
        print("  " + s)
    checks = [b for b in bets if b["notes"].startswith("CHECK")]
    for b in checks:
        print(f"  [CHECK] {b['bet_id']}: {b['notes']}")


if __name__ == "__main__":
    main()
