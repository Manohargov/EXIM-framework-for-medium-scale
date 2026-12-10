"""Top-level orchestrator — the whole MSM app as one LangGraph.

This is where "whole app converted to LangGraph" becomes concrete: the customer,
clearance, transit, returns and document workflows are compiled subgraphs used as
nodes. Because every subgraph shares ``EcomopsState``, composing them needs no
adapters — they simply read and write the same notebook.

```
                        ┌── workflow=document ──▶ documents ──┐
                        │                                     │
START ──▶ choose_entry ─┼── workflow=overstock ─▶ clearance ──┤
                        │                            │        │
                        └── workflow=customer ─▶ customer     │
                                                  │          │
                                    ┌─────────────┴──────┐   │
                                 return-like        demand   │
                                    │                  │     │
                                    ▼                  ▼     │
                                 returns ──▶ END   clearance ─┴─▶ transit ──▶ END
```
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from ..config import V2Config
from ..state import State
from ._shared import product_summary
from .customer import PURCHASE_LIKE, RETURN_LIKE


# The customer graph writes its intent as JSON; reading the enum value from the
# dict avoids re-validating a Pydantic model just to route.
def _intent_type(state: State) -> str:
    intent = state.get("intent") or {}
    return str(intent.get("intent_type", ""))


def build_operations_graph(
    system: Any,
    subgraphs: dict[str, Any],
    config: V2Config | None = None,
    *,
    checkpointer: BaseCheckpointSaver,
) -> Any:
    """Compile the parent graph. ``system`` is a v1 ``EcomopsSystem``."""
    config = config or V2Config()

    def choose_entry(state: State) -> str:
        return state.get("workflow") or "customer"

    def prepare_overstock(state: State) -> dict[str, Any]:
        """Reimplement v1's ``report_stock_levels`` as a pure state node."""
        products = system.inventory.overstocked(
            min_age_days=90, min_stock=100
        )
        return {"overstock": [product_summary(p) for p in products[:25]]}

    def route_after_customer(state: State) -> str:
        kind = _intent_type(state)
        if kind in RETURN_LIKE:
            return "returns"
        if kind in PURCHASE_LIKE and state.get("demand"):
            return "clearance"
        return "end"

    builder = StateGraph(State)
    builder.add_node("prepare_overstock", prepare_overstock)
    builder.add_node("customer", subgraphs["customer"])
    builder.add_node("clearance", subgraphs["clearance"])
    builder.add_node("transit", subgraphs["transit"])
    builder.add_node("returns", subgraphs["returns"])
    builder.add_node("documents", subgraphs["documents"])

    builder.add_conditional_edges(
        START, choose_entry,
        {
            "customer": "customer",
            "overstock": "prepare_overstock",
            "exception": "transit",
            "document": "documents",
        },
    )
    builder.add_edge("prepare_overstock", "clearance")
    builder.add_conditional_edges(
        "customer",
        route_after_customer,
        {"returns": "returns", "clearance": "clearance", "end": END},
    )
    builder.add_edge("clearance", "transit")
    builder.add_edge("returns", END)
    builder.add_edge("transit", END)
    builder.add_edge("documents", END)
    return builder.compile(checkpointer=checkpointer)


__all__ = ["build_operations_graph"]
