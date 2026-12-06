import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app import db
from app.main import app
import mcp_server


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "ops_test.db"
    monkeypatch.setenv("OPS_DB_PATH", str(db_file))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("WEBHOOK_SECRET", raising=False)
    db.seed_sample_data(str(db_file))
    with TestClient(app) as c:
        yield c


def test_health_and_ops_alerts(client: TestClient) -> None:
    assert client.get("/health").status_code == 200
    alerts = client.get("/ops/alerts").json()
    assert alerts["low_stock_count"] == 2
    assert alerts["delayed_orders_count"] == 2


def test_webhook_order_creation_and_idempotency(client: TestClient) -> None:
    payload = {
        "event_id": "evt-ml-9001",
        "channel": "mercadolibre",
        "external_order_id": "ML-MX-9001",
        "sku": "SKU-CAM-002",
        "quantity": 4,
        "total_mxn": 3196.0,
        "status": "pending",
    }
    r1 = client.post("/webhooks/orders", json=payload)
    assert r1.status_code == 201
    assert r1.json()["status"] == "order_created"
    assert r1.json()["remaining_stock"] == 60

    # Replaying the exact same event_id must NOT double-deduct stock
    r2 = client.post("/webhooks/orders", json=payload)
    assert r2.status_code == 201
    assert r2.json()["status"] == "duplicate_ignored"


def test_webhook_unknown_sku_returns_404(client: TestClient) -> None:
    res = client.post(
        "/webhooks/orders",
        json={
            "event_id": "evt-bad-sku",
            "channel": "shopify",
            "external_order_id": "SHP-MX-9999",
            "sku": "SKU-NO-EXISTE",
            "quantity": 1,
            "total_mxn": 100.0,
        },
    )
    assert res.status_code == 404


def test_agent_routes_order_and_stock_tools(client: TestClient) -> None:
    r_order = client.post("/agent/ask", json={"question": "Cual es el estatus de la orden AMZ-MX-1001?"})
    assert r_order.status_code == 200
    body = r_order.json()
    assert body["tool_calls"][0]["tool"] == "get_order_status"
    assert "AMZ-MX-1001" in body["answer"]

    r_stock = client.post("/agent/ask", json={"question": "Que SKUs tienen stock bajo?"})
    assert r_stock.status_code == 200
    assert r_stock.json()["tool_calls"][0]["tool"] == "check_low_stock"
    assert "SKU-AUD-001" in r_stock.json()["answer"]


def test_mcp_jsonrpc_stdio_protocol(tmp_path: Path) -> None:
    db_file = str(tmp_path / "mcp_test.db")
    db.seed_sample_data(db_file)

    init_resp = mcp_server.handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, db_path=db_file)
    assert init_resp["result"]["serverInfo"]["name"] == "ecommerce-ops-mcp"

    list_resp = mcp_server.handle_rpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, db_path=db_file)
    names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {"get_order_status", "check_low_stock", "summarize_channel_sales", "flag_delayed_orders"} == names

    call_resp = mcp_server.handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "summarize_channel_sales", "arguments": {"channel": "amazon_mx"}},
        },
        db_path=db_file,
    )
    assert call_resp["result"]["isError"] is False
    parsed = json.loads(call_resp["result"]["content"][0]["text"])
    assert parsed[0]["channel"] == "amazon_mx"
    assert parsed[0]["order_count"] == 2
