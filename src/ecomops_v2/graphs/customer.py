"""Customer requirements graph — intent → catalogue match → clarification loop.

This is the best file for seeing all three core ideas at once:

* **State**: ``request_text``, ``intent``, ``items`` and ``unresolved`` live in the
  shared notebook.
* **Graph**: nodes connected by a conditional edge.
* **Loop**: if items cannot be matched, the graph pauses with ``interrupt()``,
  takes the operator's answer, and edges back to ``capture_intent`` — exactly the
  kind of cycle a plain LangChain chain cannot express.
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ecomops.events import (
    CustomerIntent,
    CustomerIntentCaptured,
    DemandSignal,
    IntentNeedsClarification,
    LineItem,
)

from ..config import V2Config
from ..state import State
from ._shared import as_json, ask_llm, audit, await_sync

_INSTRUCTIONS = (
    "Extract the customer's intent as JSON with keys: intent_type, items "
    "([{query, quantity}]), destination, urgency, constraints, summary."
)

PURCHASE_LIKE = {"purchase", "bulk_order"}
RETURN_LIKE = {"return", "complaint"}


def build_customer_graph(
    system: Any,
    config: V2Config | None = None,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
) -> Any:
    """Compile the customer-requirements subgraph.

    ``system`` is a v1 ``EcomopsSystem`` (or anything exposing ``llm`` and
    ``inventory``). Reusing it means all deterministic rules stay identical.
    """
    config = config or V2Config()
    inventory = system.inventory
    llm = system.llm

    def capture_intent(state: State) -> dict[str, Any]:
        payload = {
            "request_text": state["request_text"],
            "customer_id": state.get("customer_id", "customer"),
            "catalogue": inventory.catalogue_names(),
        }
        data, backend = await_sync(ask_llm(
            llm, task="capture_intent", instructions=_INSTRUCTIONS,
            payload=payload, schema=CustomerIntent.model_json_schema(),
        ))
        intent = CustomerIntent.model_validate(data)
        return {"intent": as_json(intent), "llm_backend": backend}

    def match_catalogue(state: State) -> dict[str, Any]:
        intent = CustomerIntent.model_validate(state["intent"])
        resolved: list[LineItem] = []
        unresolved: list[str] = []
        for item in intent.items:
            product, _score = inventory.match(item.query, threshold=config.match_threshold)
            if product is None:
                unresolved.append(item.query)
                continue
            item.sku = product.sku
            item.product_name = product.name
            resolved.append(item)
        intent.items = resolved
        matched = bool(resolved) and not unresolved

        captured = CustomerIntentCaptured(
            customer_id=state.get("customer_id", "customer"),
            intent=intent,
            matched=matched,
            llm_backend=state.get("llm_backend", "unknown"),
            request_text=state["request_text"],
            source="ecomops_v2.customer",
        )
        update: dict[str, Any] = {
            "intent": as_json(intent),
            "items": [as_json(item) for item in resolved],
            "unresolved": unresolved,
            "needs_clarification": False,
            "events": [audit(captured)],
        }

        kind = intent.intent_type.value
        needs = (kind in PURCHASE_LIKE or kind in RETURN_LIKE) and bool(unresolved)
        if needs:
            question = (
                "We could not match these items to our catalogue: "
                + ", ".join(unresolved)
                + ". Could you rephrase or give a product name?"
            )
            clarification = IntentNeedsClarification(
                customer_id=state.get("customer_id", "customer"),
                question=question,
                unresolved_queries=unresolved,
                source="ecomops_v2.customer",
            )
            update["needs_clarification"] = True
            update["events"].append(audit(clarification))
        return update

    def route_after_match(state: State) -> str:
        """Conditional edge: ask a human, or go straight to demand emission."""
        rounds = state.get("clarification_rounds", 0)
        if state.get("needs_clarification") and rounds < config.max_clarification_rounds:
            return "ask"
        return "demand"

    def ask_clarification(state: State) -> dict[str, Any]:
        """Human-in-the-loop node. The graph pauses here and is checkpointed."""
        answer = interrupt(
            {
                "type": "clarification",
                "question": f"Unmatched items: {', '.join(state.get('unresolved', []))}",
                "prompt": "Reply with a catalogue product name. Resume with "
                "Command(resume='extra virgin olive oil').",
            }
        )
        text = answer if isinstance(answer, str) else str(answer.get("answer", ""))
        # The rule-based extractor recognises "<qty> <noun phrase>", so wrap the
        # human's answer in a synthetic line when re-running intent capture.
        synthetic = " ".join(f"1 {query}" for query in state.get("unresolved", []))
        return {
            "messages": [HumanMessage(content=text)],
            "request_text": f"{state['request_text']}\n{synthetic} {text}".strip(),
            "clarification": text,
            "clarification_rounds": state.get("clarification_rounds", 0) + 1,
            "needs_clarification": False,
        }

    def emit_demand(state: State) -> dict[str, Any]:
        intent = CustomerIntent.model_validate(state["intent"])
        if intent.intent_type.value not in PURCHASE_LIKE:
            return {}
        signals = []
        for item in state.get("items", []):
            signals.append(
                DemandSignal(
                    customer_id=state.get("customer_id", "customer"),
                    sku=item["sku"],
                    product_name=item["product_name"],
                    quantity=item["quantity"],
                    urgency=intent.urgency,
                    intent_type=intent.intent_type,
                    destination=intent.destination,
                    source="ecomops_v2.customer",
                )
            )
        return {
            "demand": [audit(signal) for signal in signals],
            "events": [audit(signal) for signal in signals],
        }

    builder = StateGraph(State)
    builder.add_node("capture_intent", capture_intent)
    builder.add_node("match_catalogue", match_catalogue)
    builder.add_node("ask_clarification", ask_clarification)
    builder.add_node("emit_demand", emit_demand)

    builder.add_edge(START, "capture_intent")
    builder.add_edge("capture_intent", "match_catalogue")
    builder.add_conditional_edges(
        "match_catalogue", route_after_match, {"ask": "ask_clarification", "demand": "emit_demand"}
    )
    builder.add_edge("ask_clarification", "capture_intent")  # the loop
    builder.add_edge("emit_demand", END)
    return builder.compile(checkpointer=checkpointer)


__all__ = ["build_customer_graph"]
