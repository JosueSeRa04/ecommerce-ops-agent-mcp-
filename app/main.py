from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import logging
import os
from typing import Any

from fastapi import FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field

from app import agent, db, tools

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("ecommerce_ops_api")


def log_json(event: str, **fields: Any) -> None:
    logger.info(json.dumps({"event": event, **fields}, ensure_ascii=False))


def get_db_path() -> str:
    return os.getenv("OPS_DB_PATH", db.DEFAULT_DB_PATH)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.seed_sample_data(get_db_path())
    log_json("startup_complete", db_path=get_db_path())
    yield


app = FastAPI(
    title="E-commerce Ops Agent & MCP Service",
    version="1.0.0",
    description="FastAPI webhook ingestion, operational alerts (n8n-ready), and LLM/MCP tool-calling service.",
    lifespan=lifespan,
)


class OrderWebhookPayload(BaseModel):
    event_id: str = Field(..., min_length=3, max_length=120)
    channel: str = Field(..., pattern="^(amazon_mx|mercadolibre|shopify)$")
    external_order_id: str = Field(..., min_length=3, max_length=80)
    sku: str = Field(..., min_length=3, max_length=60)
    quantity: int = Field(..., ge=1, le=500)
    total_mxn: float = Field(..., gt=0)
    status: str = Field(default="pending", pattern="^(pending|shipped|delivered|cancelled)$")


class AgentQueryRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=1000)


def _verify_signature(raw_body: str, signature: str | None) -> None:
    secret = os.getenv("WEBHOOK_SECRET")
    if not secret:
        return
    expected = hmac.new(secret.encode("utf-8"), raw_body.encode("utf-8"), hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature")


@app.get("/health")
def health() -> dict[str, str]:
    db.init_db(get_db_path())
    return {"status": "ok"}


@app.post("/webhooks/orders", status_code=status.HTTP_201_CREATED)
def receive_order_webhook(
    payload: OrderWebhookPayload,
    x_webhook_signature: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_signature(payload.model_dump_json(), x_webhook_signature)
    try:
        result = db.upsert_order_from_webhook(
            event_id=payload.event_id,
            channel=payload.channel,
            external_order_id=payload.external_order_id,
            sku=payload.sku,
            quantity=payload.quantity,
            total_mxn=payload.total_mxn,
            status=payload.status,
            raw_payload=payload.model_dump(),
            db_path=get_db_path(),
        )
    except KeyError as exc:
        log_json("webhook_unknown_sku", event_id=payload.event_id, sku=payload.sku)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    log_json("webhook_processed", **result)
    return result


@app.get("/ops/alerts")
def get_ops_alerts(max_hours: int = 24) -> dict[str, Any]:
    """n8n-friendly operational snapshot combining low-stock SKUs and delayed pending orders."""
    low_stock = tools.check_low_stock(db_path=get_db_path())
    delayed = tools.flag_delayed_orders(max_hours=max_hours, db_path=get_db_path())
    return {
        "low_stock_count": len(low_stock),
        "delayed_orders_count": len(delayed),
        "low_stock": low_stock,
        "delayed_orders": delayed,
    }


@app.get("/mcp/tools")
def list_mcp_tools() -> dict[str, Any]:
    return {"tools": tools.TOOL_SCHEMAS}


@app.post("/agent/ask")
async def ask_agent(payload: AgentQueryRequest) -> dict[str, Any]:
    result = await agent.answer_ops_question(payload.question, db_path=get_db_path())
    log_json("agent_query", mode=result["mode"], tool_count=len(result["tool_calls"]))
    return result
