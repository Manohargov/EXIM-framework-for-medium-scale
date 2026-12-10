"""Returns graph — assessment → proposal → approval → refund/replacement.

v1's returns agent kept private dicts (``_delivered``, ``_claimed``,
``_proposals``) and overrode ``on_rejected`` specially. v2 puts the equivalent
facts in the shared notebook: ``shipments`` (already recorded by transit),
``return_assessment`` and ``proposals``. The rules and event audit trail are
still v1's, so behaviour stays identical.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from ecomops.events import (
    CustomerIntent,
    RefundIssued,
    ReplacementAuthorised,
    ReturnAssessed,
    ReturnAssessment,
    ReturnNeedsOrder,
    ReturnRejected,
    ReturnRequested,
)

from ..config import V2Config
from ..state import State
from ._shared import as_json, ask_llm, audit, await_sync
from .approval import make_approval_node, propose_node
from .customer import RETURN_LIKE

_INSTRUCTIONS = (
    "Assess this return request as JSON: {action (refund|replacement|reject), "
    "eligible, refund_amount, restocking_fee, rationale}. Respect the return "
    "window; damaged goods remain eligible; never invent an amount above the "
    "order value."
)
_NOT_RESALEABLE = (
    "damaged", "broken", "defective", "faulty", "cracked", "unusable",
    "not working", "lost", "never received", "missing",
)


def _find_shipment(state: State, sku: str) -> dict[str, Any] | None:
    matches = [
        s for s in state.get("shipments", [])
        if s.get("customer_id") == state.get("customer_id") and s.get("sku") == sku
    ]
    return matches[-1] if matches else None


def _refund_executor(system: Any):
    def executor(state: State, proposal: dict[str, Any]) -> dict[str, Any]:
        p = proposal["parameters"]
        if p.get("restock", False):
            system.inventory.restock(p["sku"], p["quantity"])
        event = RefundIssued(
            customer_id=p["customer_id"],
            order_id=p.get("order_id"),
            sku=p["sku"],
            quantity=p["quantity"],
            amount=p["amount"],
            restocked=bool(p.get("restock", False)),
            decided_by=proposal.get("decided_by", "policy"),
            source="ecomops_v2.returns",
        )
        return {"status": "refunded", "amount": p["amount"], "events": [audit(event)]}

    return executor


def _replacement_executor(system: Any):
    def executor(state: State, proposal: dict[str, Any]) -> dict[str, Any]:
        p = proposal["parameters"]
        event = ReplacementAuthorised(
            customer_id=p["customer_id"],
            order_id=p.get("order_id"),
            sku=p["sku"],
            quantity=p["quantity"],
            decided_by=proposal.get("decided_by", "policy"),
            source="ecomops_v2.returns",
        )
        return {"status": "replacement", "events": [audit(event)]}

    return executor


def build_returns_graph(
    system: Any,
    config: V2Config | None = None,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    auto_approve: bool = False,
) -> Any:
    """Compile the returns subgraph."""
    config = config or V2Config()
    llm = system.llm
    policy = system.return_policy

    def assess(state: State) -> dict[str, Any]:
        intent = CustomerIntent.model_validate(state["intent"])
        if intent.intent_type.value not in RETURN_LIKE:
            return {}
        items = state.get("items", [])
        if not items:
            event = ReturnNeedsOrder(
                customer_id=state.get("customer_id", "customer"),
                question="Which product and order would you like to return? "
                "Please give the product name and your order id.",
                source="ecomops_v2.returns",
            )
            return {"events": [audit(event)], "done": True}

        item = items[0]
        sku = item.get("sku") or ""
        shipment = _find_shipment(state, sku)
        if shipment is None:
            event = ReturnNeedsOrder(
                customer_id=state.get("customer_id", "customer"),
                sku=sku or None,
                question=f"We could not find a delivery of {item.get('product_name') or sku} "
                "for this customer. Please provide the order id.",
                source="ecomops_v2.returns",
            )
            return {"events": [audit(event)], "done": True}

        quantity = int(item.get("quantity", 1))
        shipped_qty = max(1, int(shipment.get("quantity", quantity)))
        order_value = float(shipment.get("order_value", 0.0)) / shipped_qty * quantity
        routed_at = shipment.get("ts")
        days = 0
        if routed_at:
            try:
                days = max(0, (datetime.now(UTC) - datetime.fromisoformat(routed_at)).days)
            except ValueError:
                days = 0
        reason = state.get("request_text") or intent.summary

        requested = ReturnRequested(
            customer_id=state.get("customer_id", "customer"),
            sku=sku,
            product_name=item.get("product_name") or sku,
            quantity=quantity,
            order_id=shipment.get("order_id"),
            reason=reason,
            source="ecomops_v2.returns",
        )
        payload = {
            "reason": reason,
            "quantity": quantity,
            "order_value": order_value,
            "days_since_delivery": days,
            "policy": {
                "window_days": policy.window_days,
                "damaged_always_eligible": policy.damaged_always_eligible,
                "restocking_fee_pct": policy.restocking_fee_pct,
            },
        }
        data, backend = await_sync(ask_llm(
            llm, task="assess_return", instructions=_INSTRUCTIONS,
            payload=payload, schema=ReturnAssessment.model_json_schema(),
        ))
        assessment = ReturnAssessment.model_validate(data)
        assessed = ReturnAssessed(
            customer_id=state.get("customer_id", "customer"),
            sku=sku,
            quantity=quantity,
            order_id=shipment.get("order_id"),
            assessment=assessment,
            llm_backend=backend,
            source="ecomops_v2.returns",
        )
        update: dict[str, Any] = {
            "return_assessment": as_json(assessment),
            "llm_backend": backend,
            "events": [audit(requested), audit(assessed)],
            "return_context": {
                "customer_id": state.get("customer_id", "customer"),
                "sku": sku,
                "quantity": quantity,
                "order_id": shipment.get("order_id"),
                "order_value": order_value,
                "reason": reason,
                "restock": not any(w in reason.lower() for w in _NOT_RESALEABLE),
            },
        }
        if not assessment.eligible or assessment.action.value == "reject":
            rejected = ReturnRejected(
                customer_id=state["customer_id"],
                order_id=shipment.get("order_id"),
                sku=sku,
                reason=assessment.rationale,
                decided_by="policy",
                source="ecomops_v2.returns",
            )
            update["events"].append(audit(rejected))
            update["done"] = True
        return update

    propose_refund = propose_node(
        "issue_refund",
        proposing_agent="returns-refunds",
        parameters_from=lambda s: {
            "customer_id": s["return_context"]["customer_id"],
            "order_id": s["return_context"]["order_id"],
            "sku": s["return_context"]["sku"],
            "quantity": s["return_context"]["quantity"],
            "amount": s["return_assessment"]["refund_amount"]
            or s["return_context"]["order_value"],
            "restock": s["return_context"]["restock"],
            "reason": s["return_context"]["reason"],
        },
        reason_from=lambda s: s["return_assessment"]["rationale"],
        estimated_value_from=lambda s: float(s["return_context"]["order_value"]),
    )
    propose_replacement = propose_node(
        "authorise_replacement",
        proposing_agent="returns-refunds",
        parameters_from=lambda s: {
            "customer_id": s["return_context"]["customer_id"],
            "order_id": s["return_context"]["order_id"],
            "sku": s["return_context"]["sku"],
            "quantity": s["return_context"]["quantity"],
            "value": s["return_context"]["order_value"],
            "reason": s["return_context"]["reason"],
        },
        reason_from=lambda s: s["return_assessment"]["rationale"],
        estimated_value_from=lambda s: float(s["return_context"]["order_value"]),
    )

    approve_refund = make_approval_node(
        "issue_refund", _refund_executor(system),
        proposing_agent="returns-refunds", auto_approve=auto_approve,
    )
    approve_replacement = make_approval_node(
        "authorise_replacement", _replacement_executor(system),
        proposing_agent="returns-refunds", auto_approve=auto_approve,
    )

    builder = StateGraph(State)
    builder.add_node("assess", assess)
    builder.add_node("propose_refund", propose_refund)
    builder.add_node("propose_replacement", propose_replacement)
    builder.add_node("approve_refund", approve_refund)
    builder.add_node("approve_replacement", approve_replacement)

    builder.add_edge(START, "assess")
    builder.add_conditional_edges(
        "assess",
        lambda s: "refund" if (s.get("return_assessment") or {}).get("action") == "refund"
        else "replacement" if (s.get("return_assessment") or {}).get("action") == "replacement"
        else "none",
        {"refund": "propose_refund", "replacement": "propose_replacement", "none": END},
    )
    builder.add_edge("propose_refund", "approve_refund")
    builder.add_edge("propose_replacement", "approve_replacement")
    builder.add_edge("approve_refund", END)
    builder.add_edge("approve_replacement", END)
    return builder.compile(checkpointer=checkpointer)


__all__ = ["build_returns_graph"]
