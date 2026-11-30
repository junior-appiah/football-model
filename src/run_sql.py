"""Run every query in a .sql file against db/football.duckdb and print the results.

Run from the project folder:
  python src/run_sql.py sql/phase1_bet_log.sql
  python src/run_sql.py sql/phase1_bet_log.sql 3     (only query number 3)

Queries in the file are separated by semicolons. A comment line like
'-- Q3: ...' just before a query is printed as its title.
"""
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "db" / "football.duckdb"


def main():
    if len(sys.argv) < 2:
        print("Usage: python src/run_sql.py sql/your_file.sql [query_number]")
        sys.exit(1)
    sql_text = Path(sys.argv[1]).read_text()
    only = int(sys.argv[2]) if len(sys.argv) > 2 else None

    con = duckdb.connect(str(DB_PATH), read_only=True)
    queries = [q.strip() for q in sql_text.split(";") if q.strip()]
    number = 0
    for q in queries:
        lines = q.splitlines()
        body = "\n".join(l for l in lines if not l.strip().startswith("--")).strip()
        if not body:
            continue
        number += 1
        if only and number != only:
            continue
        title = next((l.strip("- ").strip() for l in lines if l.strip().startswith("-- Q")), f"Query {number}")
        print(f"\n=== {title} ===")
        con.sql(body).show(max_width=200)
    con.close()


if __name__ == "__main__":
    main()
