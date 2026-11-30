# Football Betting Model (Python + SQL)

A personal project to answer one question honestly: **can a data model find bets where the bookmaker's price is wrong?**

It loads 12 seasons of results and odds from 20 European leagues into a DuckDB database, rates every team, prices every market, pulls live bookmaker odds through a REST API, and tracks every pick out of sample so that luck can be told apart from a real edge.

> Built as a learning project while I develop my Python and SQL. Stakes are tiny (pence per bet); the aim is the method, not the money.

---

## What it does

```
football-data.co.uk CSVs ──► load_matches.py ──► DuckDB (83k matches, 4.3m odds rows)
                                                     │
                       team_model.py  ◄──────────────┘   ratings for goals, corners, cards
                             │
OddsPapi REST API ──► fetch_paddy.py / sharp.py ──► bookmaker prices (Paddy Power, Pinnacle)
                             │
                      paper_trade.py ──► logs every pick, settles it, reports by market
                             │
                      tune_blend.py  ──► tests the model against the bookmaker, sets how much to trust it
```

| Step | Script | What happens |
|---|---|---|
| 1. Data | `download_football_data.py`, `load_matches.py` | Downloads 240 season files and loads them with row-count, date, duplicate and team-name checks |
| 2. Ratings | `team_model.py` | Attack/defence ratings per team, updated match by match using only past games; Poisson (goals) and negative-binomial (corners, cards) distributions |
| 3. Prices | `fetch_paddy.py` | Pulls live odds for all 20 leagues, matches team names across sources, maps 20+ market types |
| 4. Value | `paper_trade.py`, `sharp.py` | Compares the bookmaker's price with a fair price (from the model, or from Pinnacle with its margin removed) |
| 5. Testing | `paper_trade.py report`, `tune_blend.py` | Calibration, profit per £1, closing-line value, and log-loss tests of model vs bookmaker |
| 6. Routine | `week.py` | One command before the games, one before kick-off, one after |

## Results so far (honest)

| Test | Result |
|---|---|
| Paper picks settled | 749 across match result, goals, first-half goals and corners |
| Model vs bookmaker, first-half goals (1,200 lines) | The bookmaker was slightly better (log loss 0.6228 v 0.6255). An early lead on 552 lines turned out to be noise. |
| Model vs bookmaker, corners (1,591 lines) | Level; a 50/50 blend was marginally better than either |
| Corners picks after 200+ bets | Losing (−9p per £1); stopped |
| Closing-line value | −0.7% on 334 picks: no proven edge yet |

**What I learned:** a bookmaker's price already contains most of what public data can tell you, small samples mislead (the first-half "edge" vanished when the data doubled), and accumulators multiply the bookmaker's margin. So the project has moved to the standard approach professionals use: **measure a soft bookmaker against a sharp one (Pinnacle)** and only bet when the soft price is higher than the sharp fair price. That method is now being paper-tested in the same framework.

## Skills shown

- **SQL / DuckDB:** schema design, data-quality checks, joins across matches, team stats and 4.3m odds rows, analysis queries (`sql/`)
- **Python / pandas / numpy:** data pipelines, probability models (Poisson, negative binomial), vectorised pricing of 11,000+ lines a week
- **APIs:** REST requests with rate-limit handling, caching to stay inside a free quota, fuzzy name-matching between data sources
- **Statistics:** out-of-sample testing, calibration, log loss, z-scores, closing-line value, stop rules set before looking at results

## Project layout

| Folder | Contents |
|---|---|
| `src/` | Python scripts (see table above) |
| `sql/` | Saved analysis queries |
| `data/` | Local only: downloads, prices, logs and the API key never leave the laptop (see `.gitignore`) |
| `db/` | The DuckDB file, rebuilt from the CSVs |

## Running it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python src/week.py before    # results, fixtures, prices, picks, Paddy v Pinnacle list
python src/week.py close     # about an hour before kick-off: records the final prices
python src/week.py after     # settles picks and prints the report
```
Live odds need a free OddsPapi key in `data/oddspapi_key.txt` (not included).

## Data sources
- Results, match stats and historic odds: [football-data.co.uk](https://www.football-data.co.uk)
- Live odds: [OddsPapi](https://oddspapi.io) (free plan)

*Personal project. Not betting advice.*
