# E-commerce Ops Agent & MCP Server

Operational Python/FastAPI service + standalone **Model Context Protocol (MCP)** server designed for multi-channel e-commerce operations (Amazon MX, MercadoLibre, Shopify): idempotent order webhooks, low-stock and SLA delay alerts (n8n-ready), structured JSON logging, and LLM tool-calling with Anthropic Claude API (plus deterministic offline tool-router fallback).

---

## Architecture

```text
Marketplaces / n8n ──► POST /webhooks/orders (HMAC + Idempotency) ──► SQLite (orders, inventory, webhook_events)
                                                                                  │
n8n / Cron         ──► GET  /ops/alerts (low stock + delayed >24h) ◄──────────────┤
                                                                                  │
Claude Code / LLM  ──► mcp_server.py (JSON-RPC 2.0 stdio)  / POST /agent/ask ◄────┘
```

## Capabilities

- **Idempotent Webhooks (`POST /webhooks/orders`):** Prevents duplicate stock deductions when marketplace webhooks retry (`event_id` deduplication) and supports optional HMAC-SHA256 verification via `X-Webhook-Signature`.
- **Standalone MCP Server (`mcp_server.py`):** Implements MCP JSON-RPC 2.0 (`initialize`, `tools/list`, `tools/call`) exposing `get_order_status`, `check_low_stock`, `summarize_channel_sales`, and `flag_delayed_orders`.
- **Claude Tool-Calling Agent (`POST /agent/ask`):** Multi-turn tool-use loop with `httpx.AsyncClient(timeout=12.0)` when `ANTHROPIC_API_KEY` is set, degrading cleanly to a local tool router for zero-cost testing.
- **Production Hygiene:** Structured JSON logs to stdout, Docker + `docker-compose.yml`, and automated `pytest` tests.

## Quickstart

```bash
# Local API
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8001

# Docker
docker compose up --build

# Run standalone MCP server over stdio
python mcp_server.py

# Run test suite
pytest -v
```
