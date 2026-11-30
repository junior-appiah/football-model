# Football Long-Shot Model

A personal SQL and Python project: a DuckDB database of football results, odds and my own bets, used to find value legs for long-shot accumulators and bet builders. The betting budget is fixed at £10 a month, whatever the model says.

## Folder layout

| Folder | What goes in it |
|---|---|
| `data/raw/` | Files you download (football-data.co.uk CSVs and so on). Not uploaded to GitHub. |
| `data/bets/` | Your bet log: `my_bets.csv` (one row per slip) and `my_legs.csv` (one row per pick). |
| `db/` | `football.duckdb`, the database. It is rebuilt from the CSVs, so it is not uploaded either. |
| `sql/` | Saved SQL questions. |
| `src/` | Python scripts. |

---

# Phase 0: set-up on a Mac (about 30-45 minutes, £0)

**Terminal** is the Mac app where you type commands. Open it with Cmd + Space, type `Terminal`, press Enter. Anything in a grey box below is a command: paste it in and press Enter.

### 1. Install Python
1. Go to https://www.python.org/downloads/ and click the big yellow **Download Python 3.x** button.
2. Open the downloaded `.pkg` file and click through the installer.
3. At the end, a Finder window opens. Double-click **Install Certificates.command**. (It lets Python download files safely later.)
4. Check it worked. In Terminal:
   ```
   python3 --version
   ```
   You should see something like `Python 3.13.x`.

### 2. Install Git (tracks changes to your code and sends it to GitHub)
```
git --version
```
If Git is missing, the Mac shows a pop-up offering to install the "command line developer tools". Click **Install** and wait about 5-10 minutes. Run `git --version` again afterwards.

### 3. Install VS Code (the editor where you read and write code)
1. Download from https://code.visualstudio.com/ and drag **Visual Studio Code** into your Applications folder.
2. Open it, click the Extensions icon (four squares on the left), search **Python**, and install the one by Microsoft.
3. Press Cmd + Shift + P, type `shell command`, and choose **Shell Command: Install 'code' command in PATH**. You can now open folders from Terminal with `code`.

### 4. Put the project folder in place
1. Unzip `football-model.zip`.
2. Move the `football-model` folder into your home folder (the one with your name, next to Documents and Downloads).
3. In Terminal:
   ```
   cd ~/football-model
   code .
   ```
   VS Code opens the project. From now on, use the Terminal built into VS Code: menu **Terminal > New Terminal**.

### 5. Make a virtual environment and install DuckDB
A **virtual environment** is a private box of Python packages for this project only, so nothing clashes with the rest of your Mac. In the VS Code terminal:
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
Your prompt now starts with `(.venv)`. **Every time you reopen the project**, run `source .venv/bin/activate` first. (VS Code may do this for you: if it asks "select interpreter", pick the one with `.venv` in its name.)

### 6. Phase 0 gate
```
python src/hello.py
```
You should see "Python works" and a small table saying **DuckDB works**. That is the gate: Python ran, and DuckDB ran a SQL query.

### 7. GitHub (your portfolio)
1. Sign up free at https://github.com.
2. Tell Git who you are (use the email you signed up with):
   ```
   git config --global user.name "Junior Appiah"
   git config --global user.email "you@example.com"
   ```
3. Save your first snapshot (a **commit**) on your Mac:
   ```
   git init
   git add .
   git commit -m "Phase 0: project set-up"
   ```
4. Uploading to GitHub needs a sign-in step. Do this part together with Claude in the chat: it takes two minutes but varies by account.

Your real `my_bets.csv` and `my_legs.csv` are listed in `.gitignore`, so they stay private on your Mac and are never uploaded.

---

# Phase 1: your bet log

### Where your history is
Paddy Power and Betfair show settled bets in your account's bet history (assumption: I have not opened their pages, and older bets may need a date filter). If your history does not go back far enough, you can send a **Subject Access Request** (a UK GDPR right to a copy of the data a company holds on you). They must reply within one month (UK GDPR rule, from my own knowledge).

### The quick way: paste from Paddy Power
1. On your laptop, open paddypower.com → **My Bets → Settled**, open every slip, press Cmd + A then Cmd + C.
2. Paste into a new TextEdit file (Format → Make Plain Text) and save it in `data/raw/`, e.g. `paddypower_paste_2026-12-01.txt`.
3. Run the parser on **all** your pastes at once (duplicates are removed automatically):
   ```
   python src/parse_paddypower.py data/raw/paddypower_paste_*.txt
   python src/load_bets.py
   ```
Horse racing slips are skipped, because the model is football only. The parser rewrites `my_bets.csv` and `my_legs.csv` each time, so keep every paste file.

### How to fill in the two CSVs by hand (other bookies)
Open `data/bets/my_bets.csv` and `data/bets/my_legs.csv` in Excel (or Numbers), type one row per bet and one row per leg, and save as **CSV**. The two `example_` files show filled-in rows (made up, for testing only).

**`my_bets.csv`: one row per slip**

| Column | What to type | Example |
|---|---|---|
| bet_id | Any unique label you choose | `B001` |
| placed_date | Day/month/year | `02/11/2026` |
| bookie | Bookie name | `Paddy Power` |
| bet_type | `single`, `double`, `treble`, `acca`, `bet_builder` (one game) or `multi_builder` (several games) | `bet_builder` |
| stake | Pounds staked | `1` |
| total_odds | As shown on the slip: fractional, `evens` or decimal | `495/1` |
| num_legs | Number of picks | `3` |
| status | `won`, `lost`, `void`, `cashed_out` or `pending` | `lost` |
| returned | Pounds paid back (0 if lost) | `0` |
| free_bet | `yes` or `no` | `no` |
| notes | Anything | `lost by one card` |

**`my_legs.csv`: one row per pick**

| Column | What to type | Example |
|---|---|---|
| bet_id | Same label as the slip | `B001` |
| leg_no | 1, 2, 3… | `1` |
| match_date | Day/month/year | `02/11/2026` |
| league | League name | `Championship` |
| home_team / away_team | Team names | `Huddersfield` / `Brentford` |
| market | `result`, `over_under_goals`, `btts`, `player_card`, `player_goal`, `player_assist`, `correct_score`, `ht_ft`, `to_qualify`, `cards_total`, `corners` or `other` | `player_card` |
| selection | The pick | `Over`, `Yes`, `Home`, `Away`, `Draw` |
| line | The number, if there is one | `2.5` |
| player_name | For player bets | `Player Name` |
| leg_odds | The leg's own price if shown (bet builders often hide it; leave blank) | `5/1` |
| result | `won`, `lost`, `void` or `pending` | `lost` |
| notes | Anything | |

### Load and check
```
python src/load_bets.py --example    # test with the made-up bets first
python src/load_bets.py              # then your real bets
```
The script prints **[FIX]** with the exact rows if something is wrong (unreadable odds, a leg with no matching slip, the wrong number of legs). Fix the CSV, save, and run it again.

### Ask your bets questions
```
python src/run_sql.py sql/phase1_bet_log.sql       # all 8 questions
python src/run_sql.py sql/phase1_bet_log.sql 5     # just question 5 (near misses)
```

| # | Question |
|---|---|
| Q1 | Total staked, returned, profit |
| Q2 | Spend per month against the £10 rule |
| Q3 | Hit rate by market vs what the odds implied |
| Q4 | Which markets kill your slips most often |
| Q5 | Bets lost by exactly one leg, and what they would have paid |
| Q6 | Results by number of legs |
| Q7 | Hit rate by league (filled in once Phase 2 matches teams to leagues) |
| Q8 | Legs lost per slip: how close each one really was |

### Phase 1 gate
At least **30 bets** logged and every check passing. The loader prints `Phase 1 gate: X of 30 bets logged`.

---

# Phase 2: load the match data

```
python src/download_football_data.py     # fetch results, stats and odds (skips files you already have)
python src/load_matches.py               # build matches, team_match_stats, odds, teams tables + run the checks
python src/load_bets.py                  # reload your bets
python src/link_bets.py                  # link your legs to matches and fill in the league
```
Gate: `load_matches.py` ends with **Phase 2 gate: PASSED** (file row counts match, no team under two names).
If `link_bets.py` matches a game wrongly, add a line to `data/team_aliases.csv` (`bookie_name,football_data_name`).

---

# Phase 3b: the pattern factory

```
python src/pattern_factory.py
```
Tests thousands of patterns: discover on 2015/16-2022/23, confirm on 2023/24-now, then a luck check
(do discovered patterns stay profitable more often than random ones?). Results go to `data/output/patterns.csv`.

---

# Phase 4a: team-stat model and fair-price sheet

```
python src/download_football_data.py --refresh-current   # latest results + upcoming fixtures
python src/load_matches.py
python src/team_model.py backtest    # tunes rating speeds on 2015/16-2022/23, checks calibration on 2023/24-now
python src/team_model.py sheet       # fair prices for upcoming games -> data/output/price_sheet.csv
```
Open `price_sheet.csv` in Excel, type Paddy Power's decimal price next to a line: it is value if Paddy's price is higher than `fair_decimal`.

---

# Phase 6: paper trading (weekly routine)

Before the games:
```
python src/download_football_data.py --refresh-current
python src/load_matches.py
python src/team_model.py sheet
```
Open `data/output/price_sheet.csv`, type Paddy Power's decimal price in `paddy_decimal` for lines you would bet, save as CSV, then:
```
python src/paper_trade.py add
```
After the games (once results are in the data):
```
python src/download_football_data.py --refresh-current
python src/load_matches.py
python src/paper_trade.py settle
python src/paper_trade.py report
```
Shortcut: `python src/week.py before` and `python src/week.py after` run each half in one go.
Type Paddy prices for games you care about in `data/paddy_prices.txt` (e.g. `over 2.5 = 3/4`).

Judge a market only after 200 settled legs.

`python src/paper_trade.py picks` lists today's picks worth considering (edge 2-25%, no suspect lines).
The backtest also tunes a blend with the pre-match market for match result and over/under 2.5;
the price sheet uses it automatically.

## Automatic Paddy Power prices (fetch_paddy.py)
1. Sign up free at https://oddspapi.io and copy your API key.
2. Make `data/oddspapi_key.txt` with just the key in it.
3. `python src/fetch_paddy.py leagues` (once): matches our 20 leagues to OddsPapi's ids -> `data/oddspapi/league_map.csv`.
4. From then on `python src/week.py before` fetches Paddy's prices by itself (about 4-5 requests a run; free plan 250/month).
   Fetched prices go to `data/paddy_prices_auto.txt`. Anything you type in `data/paddy_prices.txt` still wins.
