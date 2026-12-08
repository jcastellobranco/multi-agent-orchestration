"""Fictional demo company used by the tool agent and its evaluation suite.

Everything here is synthetic: "Atlas Coffee Roasters" does not exist. The SQLite
database is generated deterministically from a fixed seed, so evaluation answers
can be checked against reference SQL instead of hand-typed numbers.
"""
from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

HANDBOOK_DIR = Path(__file__).parent / "handbook"
SEED = 20261207

COUNTRIES = ["Brazil", "Brazil", "Brazil", "Argentina", "Chile", "Portugal", "United States"]
SEGMENTS = ["retail", "cafe", "office"]
PRODUCTS = [
    ("Cerrado Natural 1kg", "coffee", 24.0),
    ("Mantiqueira Honey 1kg", "coffee", 31.5),
    ("Sul de Minas Decaf 1kg", "coffee", 27.0),
    ("Burr Grinder G2", "equipment", 189.0),
    ("Espresso Machine E1", "equipment", 899.0),
    ("Digital Scale", "accessory", 39.0),
    ("Gooseneck Kettle", "accessory", 59.0),
]
STATUSES = ["delivered"] * 8 + ["refunded", "cancelled"]

SCHEMA = """
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, country TEXT NOT NULL, segment TEXT NOT NULL);
CREATE TABLE products (id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, unit_price_usd REAL NOT NULL);
CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
                     order_date TEXT NOT NULL, status TEXT NOT NULL);
CREATE TABLE order_items (order_id INTEGER NOT NULL REFERENCES orders(id), product_id INTEGER NOT NULL REFERENCES products(id),
                          quantity INTEGER NOT NULL);
CREATE VIEW order_totals AS
  SELECT o.id AS order_id, o.customer_id, o.order_date, o.status,
         ROUND(SUM(i.quantity * p.unit_price_usd), 2) AS total_usd
  FROM orders o JOIN order_items i ON i.order_id = o.id JOIN products p ON p.id = i.product_id
  GROUP BY o.id;
"""

SCHEMA_DESCRIPTION = (
    "customers(id, name, country, segment in retail|cafe|office); "
    "products(id, name, category in coffee|equipment|accessory, unit_price_usd); "
    "orders(id, customer_id, order_date YYYY-MM-DD, status in delivered|refunded|cancelled); "
    "order_items(order_id, product_id, quantity); "
    "view order_totals(order_id, customer_id, order_date, status, total_usd)."
)


def build_database(path: str | Path) -> Path:
    """Create the demo database at `path` (overwrites). Deterministic for a given SEED."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    rng = random.Random(SEED)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.executemany("INSERT INTO products VALUES (?, ?, ?, ?)",
                       [(i, *product) for i, product in enumerate(PRODUCTS, 1)])
        customers = [(i, f"Customer {i:03d}", rng.choice(COUNTRIES), rng.choice(SEGMENTS)) for i in range(1, 61)]
        db.executemany("INSERT INTO customers VALUES (?, ?, ?, ?)", customers)
        start = date(2026, 1, 1)
        orders, items = [], []
        for order_id in range(1, 401):
            day = start + timedelta(days=rng.randrange(0, 334))
            orders.append((order_id, rng.randrange(1, 61), day.isoformat(), rng.choice(STATUSES)))
            for product_id in rng.sample(range(1, len(PRODUCTS) + 1), rng.choice([1, 1, 2, 3])):
                quantity = 1 if PRODUCTS[product_id - 1][1] != "coffee" else rng.randrange(1, 6)
                items.append((order_id, product_id, quantity))
        db.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", orders)
        db.executemany("INSERT INTO order_items VALUES (?, ?, ?)", items)
    return path
