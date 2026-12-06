import json
import os
import re
from typing import Any

import httpx

from app import db, tools

ORDER_ID_REGEX = re.compile(r"\b(?:AMZ|ML|SHP)-MX-\d+\b", re.IGNORECASE)


def _anthropic_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "input_schema": t["inputSchema"],
        }
        for t in tools.TOOL_SCHEMAS
    ]


async def _run_claude_agent(question: str, db_path: str) -> dict[str, Any] | None:
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        return None

    model = os.getenv("ANTHROPIC_MODEL", "claude-3-5-sonnet-latest")
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
    tool_calls_log: list[dict[str, Any]] = []

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            for _ in range(3):
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers=headers,
                    json={
                        "model": model,
                        "max_tokens": 512,
                        "system": (
                            "You are an e-commerce operations assistant. Always call tools before "
                            "answering questions about orders, stock, or channel revenue."
                        ),
                        "tools": _anthropic_tools(),
                        "messages": messages,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                content = data.get("content", [])
                tool_uses = [b for b in content if b.get("type") == "tool_use"]
                if not tool_uses:
                    text_parts = [b.get("text", "") for b in content if b.get("type") == "text"]
                    return {
                        "mode": "claude_tool_use",
                        "answer": " ".join(text_parts).strip(),
                        "tool_calls": tool_calls_log,
                    }

                messages.append({"role": "assistant", "content": content})
                tool_results = []
                for tu in tool_uses:
                    result = tools.execute_tool(tu["name"], tu.get("input", {}), db_path=db_path)
                    tool_calls_log.append({"tool": tu["name"], "arguments": tu.get("input", {}), "result": result})
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tu["id"],
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )
                messages.append({"role": "user", "content": tool_results})
    except (httpx.HTTPError, KeyError, ValueError):
        return None
    return None


def _run_local_tool_router(question: str, db_path: str) -> dict[str, Any]:
    """Deterministic tool router so the ops agent can be tested offline without API keys."""
    q = question.lower()
    calls: list[dict[str, Any]] = []

    match = ORDER_ID_REGEX.search(question)
    if match:
        oid = match.group(0).upper()
        res = tools.execute_tool("get_order_status", {"external_order_id": oid}, db_path=db_path)
        calls.append({"tool": "get_order_status", "arguments": {"external_order_id": oid}, "result": res})
        if res.get("found"):
            answer = (
                f"Order {oid} ({res['channel']}) is currently '{res['status']}' "
                f"for {res['quantity']}x {res['product_name']} (MXN ${res['total_mxn']})."
            )
        else:
            answer = f"Order {oid} was not found in the operations database."
        return {"mode": "local_tool_router", "answer": answer, "tool_calls": calls}

    if any(k in q for k in ("stock", "inventario", "agot", "reorder", "sku")):
        res = tools.execute_tool("check_low_stock", {}, db_path=db_path)
        calls.append({"tool": "check_low_stock", "arguments": {}, "result": res})
        skus = ", ".join(f"{r['sku']} ({r['stock_qty']}/{r['reorder_point']})" for r in res) or "none"
        return {
            "mode": "local_tool_router",
            "answer": f"Low-stock SKUs requiring reorder: {skus}.",
            "tool_calls": calls,
        }

    if any(k in q for k in ("retras", "delay", "pendiente", "sla", "tarde")):
        res = tools.execute_tool("flag_delayed_orders", {"max_hours": 24}, db_path=db_path)
        calls.append({"tool": "flag_delayed_orders", "arguments": {"max_hours": 24}, "result": res})
        ids = ", ".join(r["external_order_id"] for r in res) or "none"
        return {
            "mode": "local_tool_router",
            "answer": f"Pending orders delayed >24h ({len(res)}): {ids}.",
            "tool_calls": calls,
        }

    channel = None
    for candidate in ("amazon_mx", "mercadolibre", "shopify"):
        if candidate.replace("_mx", "") in q:
            channel = candidate
            break
    res = tools.execute_tool("summarize_channel_sales", {"channel": channel}, db_path=db_path)
    calls.append({"tool": "summarize_channel_sales", "arguments": {"channel": channel}, "result": res})
    summary = "; ".join(
        f"{r['channel']}: {r['order_count']} orders / MXN ${r['revenue_mxn']}" for r in res
    ) or "no orders found"
    return {
        "mode": "local_tool_router",
        "answer": f"Sales summary — {summary}.",
        "tool_calls": calls,
    }


async def answer_ops_question(question: str, db_path: str = db.DEFAULT_DB_PATH) -> dict[str, Any]:
    claude_res = await _run_claude_agent(question, db_path=db_path)
    if claude_res is not None:
        return claude_res
    return _run_local_tool_router(question, db_path=db_path)
