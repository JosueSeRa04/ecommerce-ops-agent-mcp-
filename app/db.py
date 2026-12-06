from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
from typing import Any, Iterator

DEFAULT_DB_PATH = os.getenv("OPS_DB_PATH", "ops_agent.db")


@contextmanager
def get_connection(db_path: str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                sku TEXT PRIMARY KEY,
                product_name TEXT NOT NULL,
                stock_qty INTEGER NOT NULL,
                reorder_point INTEGER NOT NULL,
                unit_cost_mxn REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                external_order_id TEXT NOT NULL UNIQUE,
                channel TEXT NOT NULL,
                sku TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                total_mxn REAL NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (sku) REFERENCES inventory(sku)
            );

            CREATE TABLE IF NOT EXISTS webhook_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                received_at TEXT NOT NULL
            );
            """
        )


def seed_sample_data(db_path: str = DEFAULT_DB_PATH) -> None:
    """Seed realistic Mexican e-commerce sample data if tables are empty."""
    init_db(db_path)
    now = datetime.now(timezone.utc)
    with get_connection(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
        if count > 0:
            return

        inventory_rows = [
            ("SKU-AUD-001", "Audifonos Bluetooth Pro", 8, 25, 210.0),
            ("SKU-CAM-002", "Camara Seguridad WiFi 360", 64, 20, 340.0),
            ("SKU-CAR-003", "Cargador GaN 65W USB-C", 5, 30, 185.0),
            ("SKU-LAM-004", "Lampara Escritorio LED", 42, 15, 160.0),
        ]
        conn.executemany(
            "INSERT INTO inventory (sku, product_name, stock_qty, reorder_point, unit_cost_mxn) VALUES (?, ?, ?, ?, ?)",
            inventory_rows,
        )

        orders_rows = [
            ("AMZ-MX-1001", "amazon_mx", "SKU-AUD-001", 2, 1198.0, "pending", (now - timedelta(hours=36)).isoformat()),
            ("ML-MX-2001", "mercadolibre", "SKU-CAM-002", 1, 799.0, "shipped", (now - timedelta(hours=10)).isoformat()),
            ("SHP-MX-3001", "shopify", "SKU-CAR-003", 3, 1497.0, "pending", (now - timedelta(hours=52)).isoformat()),
            ("AMZ-MX-1002", "amazon_mx", "SKU-LAM-004", 2, 898.0, "delivered", (now - timedelta(hours=20)).isoformat()),
        ]
        conn.executemany(
            """
            INSERT INTO orders (external_order_id, channel, sku, quantity, total_mxn, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            orders_rows,
        )


def upsert_order_from_webhook(
    event_id: str,
    channel: str,
    external_order_id: str,
    sku: str,
    quantity: int,
    total_mxn: float,
    status: str,
    raw_payload: dict[str, Any],
    db_path: str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Idempotent webhook ingestion: duplicate event_id or external_order_id is safely ignored."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        existing_event = conn.execute(
            "SELECT id FROM webhook_events WHERE event_id = ?", (event_id,)
        ).fetchone()
        if existing_event:
            return {"status": "duplicate_ignored", "event_id": event_id, "external_order_id": external_order_id}

        sku_row = conn.execute("SELECT stock_qty FROM inventory WHERE sku = ?", (sku,)).fetchone()
        if not sku_row:
            raise KeyError(f"Unknown SKU: {sku}")

        conn.execute(
            "INSERT INTO webhook_events (event_id, source, payload_json, received_at) VALUES (?, ?, ?, ?)",
            (event_id, channel, json.dumps(raw_payload), now_iso),
        )

        existing_order = conn.execute(
            "SELECT id FROM orders WHERE external_order_id = ?", (external_order_id,)
        ).fetchone()
        if existing_order:
            conn.execute(
                "UPDATE orders SET status = ? WHERE external_order_id = ?",
                (status, external_order_id),
            )
            return {"status": "order_updated", "event_id": event_id, "external_order_id": external_order_id}

        conn.execute(
            """
            INSERT INTO orders (external_order_id, channel, sku, quantity, total_mxn, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (external_order_id, channel, sku, quantity, total_mxn, status, now_iso),
        )
        new_stock = max(0, int(sku_row["stock_qty"]) - quantity)
        conn.execute("UPDATE inventory SET stock_qty = ? WHERE sku = ?", (new_stock, sku))
        return {
            "status": "order_created",
            "event_id": event_id,
            "external_order_id": external_order_id,
            "remaining_stock": new_stock,
        }
