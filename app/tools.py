from datetime import datetime, timedelta, timezone
from typing import Any

from app import db


def get_order_status(external_order_id: str, db_path: str = db.DEFAULT_DB_PATH) -> dict[str, Any]:
    with db.get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT o.external_order_id, o.channel, o.sku, i.product_name, o.quantity,
                   o.total_mxn, o.status, o.created_at
            FROM orders o
            INNER JOIN inventory i ON i.sku = o.sku
            WHERE o.external_order_id = ?
            """,
            (external_order_id,),
        ).fetchone()
        if not row:
            return {"found": False, "external_order_id": external_order_id}
        return {"found": True, **dict(row)}


def check_low_stock(threshold_override: int | None = None, db_path: str = db.DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    with db.get_connection(db_path) as conn:
        if threshold_override is not None:
            rows = conn.execute(
                """
                SELECT sku, product_name, stock_qty, reorder_point, unit_cost_mxn
                FROM inventory
                WHERE stock_qty <= ?
                ORDER BY stock_qty ASC
                """,
                (threshold_override,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT sku, product_name, stock_qty, reorder_point, unit_cost_mxn
                FROM inventory
                WHERE stock_qty <= reorder_point
                ORDER BY stock_qty ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]


def summarize_channel_sales(channel: str | None = None, db_path: str = db.DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    with db.get_connection(db_path) as conn:
        if channel:
            rows = conn.execute(
                """
                SELECT channel, COUNT(*) AS order_count, SUM(quantity) AS units_sold,
                       ROUND(SUM(total_mxn), 2) AS revenue_mxn
                FROM orders
                WHERE LOWER(channel) = LOWER(?)
                GROUP BY channel
                """,
                (channel,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT channel, COUNT(*) AS order_count, SUM(quantity) AS units_sold,
                       ROUND(SUM(total_mxn), 2) AS revenue_mxn
                FROM orders
                GROUP BY channel
                ORDER BY revenue_mxn DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]


def flag_delayed_orders(max_hours: int = 24, db_path: str = db.DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_hours)).isoformat()
    with db.get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT external_order_id, channel, sku, quantity, total_mxn, status, created_at
            FROM orders
            WHERE status = 'pending' AND created_at <= ?
            ORDER BY created_at ASC
            """,
            (cutoff,),
        ).fetchall()
        return [dict(r) for r in rows]


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_order_status",
        "description": "Look up an e-commerce order by external_order_id (e.g. AMZ-MX-1001, ML-MX-2001).",
        "inputSchema": {
            "type": "object",
            "properties": {"external_order_id": {"type": "string"}},
            "required": ["external_order_id"],
        },
    },
    {
        "name": "check_low_stock",
        "description": "Return SKUs at or below reorder point (or optional custom threshold).",
        "inputSchema": {
            "type": "object",
            "properties": {"threshold_override": {"type": "integer", "minimum": 0}},
        },
    },
    {
        "name": "summarize_channel_sales",
        "description": "Aggregate order count, units sold, and MXN revenue by marketplace channel.",
        "inputSchema": {
            "type": "object",
            "properties": {"channel": {"type": "string", "description": "amazon_mx, mercadolibre, or shopify"}},
        },
    },
    {
        "name": "flag_delayed_orders",
        "description": "Find pending orders older than max_hours (default 24h) for traffic/fulfillment alerts.",
        "inputSchema": {
            "type": "object",
            "properties": {"max_hours": {"type": "integer", "default": 24, "minimum": 1}},
        },
    },
]


def execute_tool(name: str, arguments: dict[str, Any], db_path: str = db.DEFAULT_DB_PATH) -> Any:
    if name == "get_order_status":
        return get_order_status(arguments["external_order_id"], db_path=db_path)
    if name == "check_low_stock":
        return check_low_stock(arguments.get("threshold_override"), db_path=db_path)
    if name == "summarize_channel_sales":
        return summarize_channel_sales(arguments.get("channel"), db_path=db_path)
    if name == "flag_delayed_orders":
        return flag_delayed_orders(int(arguments.get("max_hours", 24)), db_path=db_path)
    raise ValueError(f"Unknown tool: {name}")
