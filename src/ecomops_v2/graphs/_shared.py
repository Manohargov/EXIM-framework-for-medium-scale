"""Small helpers shared by the v2 graph nodes.

The nodes deliberately *reuse* v1's domain objects (event classes, inventory,
LLM, PDF pipeline) while doing their own orchestration. That is the whole point
of v2: swap the control flow, keep the domain.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from ecomops.events import Event
from ecomops.llm import LLMResult

from ..state import State


def audit(event: Event) -> dict[str, Any]:
    """Turn a v1 Pydantic Event into a JSON-safe dict for the state audit trail."""
    return event.model_dump(mode="json")


def emit(event: Event) -> dict[str, Any]:
    """Return the state update that records an event in the audit trail."""
    return {"events": [audit(event)]}


async def ask_llm(
    llm: Any,
    *,
    task: str,
    instructions: str,
    payload: dict[str, Any],
    schema: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """Wrap v1's ``LLM.complete`` and return ``(data, backend)``.

    Keeping this adapter tiny makes it obvious that LangGraph does not require a
    LangChain chat model: any async callable works as a node's brain.
    """
    result: LLMResult = await llm.complete(
        task=task, instructions=instructions, payload=payload, schema=schema
    )
    return result.data, result.backend


def await_sync(coro: Any) -> Any:
    """Run v1's async ``LLM.complete`` from a synchronous LangGraph node.

    Nodes in v2 are synchronous so the whole framework can be driven with
    ``graph.invoke``/``stream`` from CLI, tests and Streamlit. The domain LLM is
    async, so this small bridge runs it in a fresh event loop — in a worker
    thread when a loop is already running (e.g. inside an async server).
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    box: dict[str, Any] = {}

    def worker() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # re-raised on the calling thread
            box["error"] = exc

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box["value"]


def as_json(value: Any) -> dict[str, Any]:
    """Pydantic v2 helper for dumping nested models into checkpointable state."""
    return value.model_dump(mode="json")


def product_summary(product: Any) -> dict[str, Any]:
    return {
        "sku": product.sku,
        "name": product.name,
        "category": product.category,
        "unit_price": product.unit_price,
        "stock": product.stock,
        "age_days": product.age_days,
    }


def last_message_text(state: State) -> str:
    """Convenience for the human answers appended by interrupt nodes."""
    return str(state.get("clarification") or "")
