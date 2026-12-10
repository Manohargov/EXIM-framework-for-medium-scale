"""Transit graph — route a shipment, or resolve a carrier exception.

Two entry points share the same state and the same approval helper:

* ``workflow="customer"`` arrives from clearance with a reservation in
  ``state["actions"]`` → plan route → approve dispatch → record shipment.
* ``workflow="exception"`` arrives with ``state["exception"]`` → assess →
  approve resolution → record outcome.

The conditional edge out of ``START`` is how one compiled graph serves both.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from ecomops.events import (
    DeliveryExceptionReported,
    DeliveryExceptionResolved,
    ExceptionResolution,
    RoutePlan,
    ShipmentRouted,
)

from ..config import V2Config
from ..state import State
from ._shared import as_json, ask_llm, audit, await_sync
from .approval import make_approval_node, propose_node

_PLAN_INSTRUCTIONS = (
    "Choose a carrier and service level as JSON: {carrier, service_level, eta_days, "
    "cost, risk, rationale}. Balance speed against cost and the urgency the "
    "customer asked for."
)
_EXCEPTION_INSTRUCTIONS = (
    "A delivery exception occurred. Propose a resolution as JSON: {action "
    "(reroute|replace|refund|delay_accepted), carrier, eta_days, cost, rationale}."
)


def _reserved(state: State) -> dict[str, Any] | None:
    return next(
        (
            a for a in state.get("actions", [])
            if a.get("action") == "reserve_stock" and a.get("status") == "reserved"
        ),
        None,
    )


def _dispatch_executor(system: Any):
    def executor(state: State, proposal: dict[str, Any]) -> dict[str, Any]:
        params = proposal["parameters"]
        plan = RoutePlan.model_validate(params["plan"])
        shipment_id = f"SHP-{params['order_id'].split('-')[-1]}"
        event = ShipmentRouted(
            shipment_id=shipment_id,
            order_id=params["order_id"],
            sku=params["sku"],
            quantity=params["quantity"],
            destination=params["destination"],
            plan=plan,
            customer_id=params["customer_id"],
            order_value=params["order_value"],
            source="ecomops_v2.transit",
        )
        return {
            "status": "routed",
            "shipment_id": shipment_id,
            "shipment": dict(as_json(event)),
            "events": [audit(event)],
        }

    return executor


def _resolve_executor(system: Any):
    def executor(state: State, proposal: dict[str, Any]) -> dict[str, Any]:
        params = proposal["parameters"]
        resolution = ExceptionResolution.model_validate(params["resolution"])
        event = DeliveryExceptionResolved(
            shipment_id=params["shipment_id"],
            resolution=resolution,
            decided_by=proposal.get("decided_by", "policy"),
            source="ecomops_v2.transit",
        )
        return {
            "status": "resolved",
            "resolution": as_json(resolution),
            "events": [audit(event)],
        }

    return executor


def build_transit_graph(
    system: Any,
    config: V2Config | None = None,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    auto_approve: bool = False,
) -> Any:
    """Compile the transit subgraph with dispatch and exception branches."""
    config = config or V2Config()
    inventory = system.inventory
    llm = system.llm

    def plan_route(state: State) -> dict[str, Any]:
        reservation = _reserved(state)
        demand = (state.get("demand") or [{}])[0]
        sku = reservation["sku"] if reservation else demand.get("sku", "")
        quantity = reservation["quantity"] if reservation else demand.get("quantity", 1)
        customer_id = reservation["customer_id"] if reservation else state.get("customer_id", "customer")
        order_id = reservation["order_id"] if reservation else "ORD-0000"
        product = inventory.products.get(sku)
        unit_price = product.unit_price if product else 0.0
        payload = {
            "sku": sku,
            "product_name": product.name if product else sku,
            "quantity": quantity,
            "destination": demand.get("destination") or "domestic",
            "urgency": demand.get("urgency", "normal"),
            "order_value": quantity * unit_price,
        }
        data, backend = await_sync(ask_llm(
            llm, task="plan_route", instructions=_PLAN_INSTRUCTIONS,
            payload=payload, schema=RoutePlan.model_json_schema(),
        ))
        plan = RoutePlan.model_validate(data)
        return {
            "plan": as_json(plan),
            "llm_backend": backend,
            "route_context": {
                "sku": sku, "quantity": quantity, "customer_id": customer_id,
                "order_id": order_id, "destination": payload["destination"],
                "order_value": payload["order_value"],
            },
        }

    propose_dispatch = propose_node(
        "dispatch_shipment",
        proposing_agent="transit-management",
        parameters_from=lambda s: {
            **s["route_context"],
            "plan": s["plan"],
            "llm_backend": s.get("llm_backend", "unknown"),
        },
        reason_from=lambda s: (
            f"{s['plan']['carrier']}/{s['plan']['service_level']}, "
            f"ETA {s['plan']['eta_days']}d, ${s['plan']['cost']:.2f} — {s['plan']['rationale']}"
        ),
        estimated_value_from=lambda s: float(s["plan"]["cost"]),
    )

    def assess_exception(state: State) -> dict[str, Any]:
        exc = state["exception"]
        shipment = state.get("shipment") or {}
        payload = {
            "shipment_id": exc.get("shipment_id", ""),
            "exception": exc["exception"],
            "detail": exc.get("detail", ""),
            "plan": shipment.get("plan", {}),
            "order_value": shipment.get("order_value", 0.0),
        }
        data, backend = await_sync(ask_llm(
            llm, task="resolve_exception", instructions=_EXCEPTION_INSTRUCTIONS,
            payload=payload, schema=ExceptionResolution.model_json_schema(),
        ))
        resolution = ExceptionResolution.model_validate(data)
        reported = DeliveryExceptionReported(
            shipment_id=payload["shipment_id"],
            exception=exc["exception"],
            detail=payload["detail"],
            source="ecomops_v2.transit",
        )
        return {
            "exception_resolution": as_json(resolution),
            "llm_backend": backend,
            "route_context": {"shipment_id": payload["shipment_id"]},
            "events": [audit(reported)],
        }

    propose_resolution = propose_node(
        "resolve_exception",
        proposing_agent="transit-management",
        parameters_from=lambda s: {
            "shipment_id": s["route_context"]["shipment_id"],
            "resolution_action": s["exception_resolution"]["action"],
            "cost": s["exception_resolution"]["cost"],
            "resolution": s["exception_resolution"],
            "llm_backend": s.get("llm_backend", "unknown"),
        },
        reason_from=lambda s: s["exception_resolution"]["rationale"],
        estimated_value_from=lambda s: float(s["exception_resolution"]["cost"]),
    )

    approve_dispatch = make_approval_node(
        "dispatch_shipment", _dispatch_executor(system),
        proposing_agent="transit-management", auto_approve=auto_approve,
    )
    approve_resolution = make_approval_node(
        "resolve_exception", _resolve_executor(system),
        proposing_agent="transit-management", auto_approve=auto_approve,
    )

    def record_shipment(state: State) -> dict[str, Any]:
        routed = next(
            (a for a in state.get("actions", []) if a.get("status") == "routed"), None
        )
        if routed is None:
            return {}
        return {"shipment": routed["shipment"], "shipments": [routed["shipment"]]}

    def choose_entry(state: State) -> str:
        return "exception" if state.get("exception") else "dispatch"

    builder = StateGraph(State)
    builder.add_node("plan_route", plan_route)
    builder.add_node("propose_dispatch", propose_dispatch)
    builder.add_node("approve_dispatch", approve_dispatch)
    builder.add_node("record_shipment", record_shipment)
    builder.add_node("assess_exception", assess_exception)
    builder.add_node("propose_resolution", propose_resolution)
    builder.add_node("approve_resolution", approve_resolution)

    builder.add_conditional_edges(
        START, choose_entry, {"dispatch": "plan_route", "exception": "assess_exception"}
    )
    builder.add_edge("plan_route", "propose_dispatch")
    builder.add_edge("propose_dispatch", "approve_dispatch")
    builder.add_edge("approve_dispatch", "record_shipment")
    builder.add_edge("record_shipment", END)
    builder.add_edge("assess_exception", "propose_resolution")
    builder.add_edge("propose_resolution", "approve_resolution")
    builder.add_edge("approve_resolution", END)
    return builder.compile(checkpointer=checkpointer)


__all__ = ["build_transit_graph"]
