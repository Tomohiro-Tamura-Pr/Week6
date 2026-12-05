"""seed_db.py: build smartdesk.db from the CSV files in data/. Run: python seed_db.py

Running it again deletes the old database and builds a fresh one.
"""
import csv
import os
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "smartdesk.db")
DATA = os.path.join(HERE, "data")

SCHEMA = """
CREATE TABLE customers (
    customer_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL,
    plan TEXT NOT NULL,
    monthly_price INTEGER NOT NULL,
    area TEXT NOT NULL,
    joined TEXT NOT NULL
);
CREATE TABLE invoices (
    invoice_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(customer_id),
    month TEXT NOT NULL,
    amount INTEGER NOT NULL,
    paid_count INTEGER NOT NULL
);
CREATE TABLE tickets (
    ticket_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(customer_id),
    created TEXT NOT NULL,
    category TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,
    subject TEXT NOT NULL
);
CREATE TABLE refund_requests (
    request_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id TEXT NOT NULL REFERENCES tickets(ticket_id),
    amount INTEGER NOT NULL,
    status TEXT NOT NULL,
    created TEXT NOT NULL
);
"""


def load(conn, table, file_name):
    with open(os.path.join(DATA, file_name), encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    columns = list(rows[0].keys())
    placeholders = ", ".join(["?"] * len(columns))
    sql = "INSERT INTO " + table + " (" + ", ".join(columns) + ") VALUES (" + placeholders + ")"
    for row in rows:
        values = []
        for column in columns:
            values.append(row[column])
        conn.execute(sql, values)
    print("Loaded", len(rows), "rows into", table)


def main():
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    load(conn, "customers", "customers.csv")
    load(conn, "invoices", "invoices.csv")
    load(conn, "tickets", "tickets.csv")
    conn.commit()
    conn.close()
    print("Created", DB_PATH)


if __name__ == "__main__":
    main()
