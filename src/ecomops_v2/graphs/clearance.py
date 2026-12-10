"""Stock clearance graph — demand/overstock → strategy → approval → side effects.

v1's ``ClearanceAgent`` did all of this inside ``react()`` + ``act()`` with three
different ``propose()`` calls and a bus round-trip per proposal. v2 makes the
two gates explicit nodes built by :func:`make_approval_node`, so the propose →
approve → execute discipline is visible in the graph instead of hidden in a
base class.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from ecomops.events import (
    ClearanceStrategy,
    ClearanceStrategyProposed,
    DiscountApplied,
    StockReservationFailed,
    StockReserved,
)

from ..config import V2Config
from ..state import State
from ._shared import as_json, ask_llm, audit, await_sync, product_summary
from .approval import make_approval_node, make_proposal

_INSTRUCTIONS = (
    "Given the stock position and the demand, propose a clearance strategy as "
    "JSON: {sku, discount_pct, bundle_with, substitute_skus, rationale}. "
    "Discount ageing or overstocked lines; never discount healthy stock."
)


def _has_pending(state: State, action: str) -> bool:
    return any(
        p.get("action") == action and p.get("status") == "pending"
        for p in state.get("proposals", [])
    )


def _reserve_executor(system: Any):
    def executor(state: State, proposal: dict[str, Any]) -> dict[str, Any]:
        params = proposal["parameters"]
        reservation = system.inventory.reserve(
            params["sku"], params["quantity"], params["customer_id"]
        )
        if reservation is None:
            product = system.inventory.products[params["sku"]]
            event = StockReservationFailed(
                sku=params["sku"],
                requested=params["quantity"],
                available=product.stock,
                customer_id=params["customer_id"],
                source="ecomops_v2.clearance",
            )
            return {"status": "failed", "sku": params["sku"], "events": [audit(event)]}
        event = StockReserved(
            sku=reservation.sku,
            quantity=reservation.quantity,
            customer_id=reservation.customer_id,
            order_id=reservation.order_id,
            source="ecomops_v2.clearance",
        )
        return {
            "status": "reserved",
            "sku": reservation.sku,
            "quantity": reservation.quantity,
            "customer_id": reservation.customer_id,
            "order_id": reservation.order_id,
            "events": [audit(event)],
        }

    return executor


def _discount_executor(system: Any):
    def executor(state: State, proposal: dict[str, Any]) -> dict[str, Any]:
        params = proposal["parameters"]
        previous, new = system.inventory.apply_discount(params["sku"], params["discount_pct"])
        event = DiscountApplied(
            sku=params["sku"],
            discount_pct=params["discount_pct"],
            previous_price=previous,
            new_price=new,
            source="ecomops_v2.clearance",
        )
        return {
            "status": "discounted",
            "sku": params["sku"],
            "discount_pct": params["discount_pct"],
            "previous_price": previous,
            "new_price": new,
            "events": [audit(event)],
        }

    return executor


def build_clearance_graph(
    system: Any,
    config: V2Config | None = None,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    auto_approve: bool = False,
) -> Any:
    """Compile the clearance subgraph."""
    config = config or V2Config()
    inventory = system.inventory
    llm = system.llm

    def develop_strategies(state: State) -> dict[str, Any]:
        """One LLM call per distinct SKU, with demand quantities summed."""
        lines: dict[str, dict[str, Any]] = {}
        for signal in state.get("demand", []):
            sku = signal["sku"]
            entry = lines.setdefault(
                sku,
                {
                    "name": signal["product_name"],
                    "quantity": 0,
                    "customer_id": signal.get("customer_id", "customer"),
                    "urgency": signal.get("urgency", "normal"),
                },
            )
            entry["quantity"] += int(signal["quantity"])
        for product in state.get("overstock", []):
            lines.setdefault(
                product["sku"],
                {"name": product["name"], "quantity": 0,
                 "customer_id": "customer", "urgency": "normal"},
            )

        strategies: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        backend = "unknown"
        for sku, line in lines.items():
            product = inventory.products[sku]
            payload = {
                "sku": sku,
                "product_name": line["name"],
                "quantity": line["quantity"],
                "urgency": line["urgency"],
                "stock": {
                    "on_hand": product.stock,
                    "age_days": product.age_days,
                    "unit_price": product.unit_price,
                },
                "substitutes": [
                    product_summary(s) for s in inventory.substitutes_for(product)
                ],
            }
            data, backend = await_sync(ask_llm(
                llm, task="develop_clearance_strategy", instructions=_INSTRUCTIONS,
                payload=payload, schema=ClearanceStrategy.model_json_schema(),
            ))
            strategy = ClearanceStrategy.model_validate(data)
            # Extra keys are plain state data (not part of v1's strategy model).
            strategies.append({
                **as_json(strategy),
                "_quantity": line["quantity"],
                "_customer_id": line["customer_id"],
            })
            events.append(
                audit(ClearanceStrategyProposed(
                    strategy=strategy,
                    trigger="demand" if line["quantity"] else "overstock",
                    llm_backend=backend,
                    source="ecomops_v2.clearance",
                ))
            )
        return {
            "strategies": strategies, "events": events,
            "llm_backend": backend if strategies else None,
        }

    def propose_reserve(state: State) -> dict[str, Any]:
        proposals = []
        for strategy in state.get("strategies", []):
            quantity = int(strategy.get("_quantity", 0))
            if quantity <= 0:
                continue
            sku = strategy["sku"]
            proposal = make_proposal(
                state, action="reserve_stock", proposing_agent="stock-clearance",
                parameters={
                    "sku": sku,
                    "quantity": quantity,
                    "customer_id": strategy.get("_customer_id", "customer"),
                },
                reason=f"hold {quantity} x {sku} for customer",
                estimated_value=float(inventory.products[sku].unit_price) * quantity,
            )
            proposal["status"] = "pending"
            proposals.append(proposal)
        return {"proposals": proposals} if proposals else {}

    def propose_discount(state: State) -> dict[str, Any]:
        proposals = []
        for strategy in state.get("strategies", []):
            pct = float(strategy.get("discount_pct", 0.0))
            if pct <= 0:
                continue
            sku = strategy["sku"]
            proposal = make_proposal(
                state, action="apply_discount", proposing_agent="stock-clearance",
                parameters={"sku": sku, "discount_pct": pct},
                reason=str(strategy.get("rationale", "clearance")),
                estimated_value=float(inventory.products[sku].inventory_value) * pct / 100,
            )
            proposal["status"] = "pending"
            proposals.append(proposal)
        return {"proposals": proposals} if proposals else {}

    approve_reserve = make_approval_node(
        "reserve_stock", _reserve_executor(system),
        proposing_agent="stock-clearance", auto_approve=auto_approve,
    )
    approve_discount = make_approval_node(
        "apply_discount", _discount_executor(system),
        proposing_agent="stock-clearance", auto_approve=auto_approve,
    )

    builder = StateGraph(State)
    builder.add_node("develop_strategies", develop_strategies)
    builder.add_node("propose_reserve", propose_reserve)
    builder.add_node("propose_discount", propose_discount)
    builder.add_node("approve_reserve", approve_reserve)
    builder.add_node("approve_discount", approve_discount)

    builder.add_edge(START, "develop_strategies")
    builder.add_conditional_edges(
        "develop_strategies",
        lambda s: "reserve" if s.get("demand") else "discount",
        {"reserve": "propose_reserve", "discount": "propose_discount"},
    )
    builder.add_edge("propose_reserve", "propose_discount")
    builder.add_conditional_edges(
        "propose_discount",
        lambda s: "reserve" if _has_pending(s, "reserve_stock") else "skip_reserve",
        {"reserve": "approve_reserve", "skip_reserve": "approve_discount"},
    )
    builder.add_conditional_edges(
        "approve_reserve",
        lambda s: "discount" if _has_pending(s, "apply_discount") else "skip_discount",
        {"discount": "approve_discount", "skip_discount": END},
    )
    builder.add_edge("approve_discount", END)
    return builder.compile(checkpointer=checkpointer)


__all__ = ["build_clearance_graph"]
