"""One command for each half of the weekly routine.

  python src/week.py before   latest results + fixtures -> price sheet -> log picks -> Paddy v Pinnacle value list
                              (fetches Paddy prices if data/oddspapi_key.txt exists,
                              plus any you typed in data/paddy_prices.txt)
  python src/week.py close    re-check Paddy prices just before kick-off (run ~1 hour before games)
  python src/week.py after    latest results -> settle picks -> report
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable

STEPS = {
    "before": [["download_football_data.py", "--refresh-current"], ["load_matches.py"],
               ["fetch_paddy.py", "fixtures"], ["team_model.py", "sheet"], ["fetch_paddy.py"], ["paper_trade.py", "add"], ["sharp.py"]],
    "close": [["fetch_paddy.py", "closing"]],
    "after": [["download_football_data.py", "--refresh-current"], ["load_matches.py"],
              ["paper_trade.py", "settle"], ["paper_trade.py", "report"], ["slips.py"],
              ["tune_blend.py"]],
}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in STEPS:
        print(__doc__)
        sys.exit(1)
    for step in STEPS[sys.argv[1]]:
        print(f"\n===== {' '.join(step)} =====")
        r = subprocess.run([PY, str(ROOT / "src" / step[0]), *step[1:]], cwd=ROOT)
        if r.returncode != 0:
            print(f"\nStopped: {step[0]} reported a problem (see above). Send the output to Claude.")
            sys.exit(r.returncode)


if __name__ == "__main__":
    main()
