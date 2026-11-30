"""Phase 0 gate test: proves Python and DuckDB both work.

Run it from the project folder with:  python src/hello.py
"""
import duckdb

print("Hello, Junior. Python works.")

# Open a temporary in-memory database (nothing is saved) and run one SQL query.
con = duckdb.connect()
con.sql("SELECT 'DuckDB works' AS message, 1 + 1 AS two, version() AS duckdb_version").show()

print("Phase 0 gate passed if you can see the table above.")
