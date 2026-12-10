"""Reusable human-approval nodes.

In v1 the approval handshake was three layers: ``Agent.propose`` published an
``ActionProposed``, ``ApprovalGate`` published ``ApprovalRequested`` or
``ActionApproved``, and the agent's ``on_approved`` called ``act()``. Three event
classes and a ``_pending`` dict, all coordinated through the bus.

In v2 the same handshake is **one node with one ``interrupt()``**:

    node starts  ->  interrupt(proposal)  ->  graph pauses & is checkpointed
    operator resumes with Command(resume={"granted": True, ...})
    node continues -> executes the action -> returns state updates

The node function itself is unchanged by the pause: LangGraph replays it from
the checkpoint, and the second time ``interrupt()`` returns the resume value
instead of pausing. That is the key trick of human-in-the-loop in LangGraph.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.types import interrupt

from ..state import State

# An executor receives the state and the approved proposal, performs the real
# side effect (reserve stock, apply a discount, issue a refund, ...), and returns
# a dict describing what happened. That dict is appended to ``state["actions"]``.
Executor = Callable[[State, dict[str, Any]], dict[str, Any]]


def audit(event: Any) -> dict[str, Any]:
    """Serialize a v1 Pydantic Event into a JSON-safe audit dict for state."""
    return event.model_dump(mode="json")


def make_proposal(
    state: State,
    *,
    action: str,
    parameters: dict[str, Any],
    reason: str,
    proposing_agent: str,
    estimated_value: float = 0.0,
) -> dict[str, Any]:
    """Build the plain-dict proposal shown to the human.

    We keep it a dict rather than a Pydantic ``ActionProposed`` because it lives
    in checkpointed state and must be JSON-serializable.
    """
    return {
        "proposal_id": f"{proposing_agent}:{action}",
        "proposing_agent": proposing_agent,
        "action": action,
        "parameters": parameters,
        "reason": reason,
        "estimated_value": estimated_value,
    }


def make_approval_node(
    action: str,
    executor: Executor,
    *,
    proposing_agent: str = "v2-agent",
    auto_approve: bool = False,
) -> Callable[[State], dict[str, Any]]:
    """Create a node that pauses for approval, then runs ``executor`` if granted.

    ``auto_approve=True`` skips the interrupt (useful in tests), mirroring v1's
    ``PolicyConfig`` automatic approvals for low-risk actions.
    """

    def approval_node(state: State) -> dict[str, Any]:
        # All pending proposals for this action are decided together — one gate
        # per action, matching v1's "settle all approvals" UI loop.
        pending = [
            p
            for p in state.get("proposals", [])
            if p.get("action") == action and p.get("status") == "pending"
        ]
        if not pending:
            return {}

        if auto_approve:
            decision: Any = {"granted": True, "decided_by": "policy", "comment": "auto"}
        else:
            # ---- the human-in-the-loop pause ---------------------------------
            decision = interrupt(
                {
                    "type": "approval",
                    "action": action,
                    "proposals": pending,
                    "reason": "; ".join(p["reason"] for p in pending),
                    "estimated_value": sum(p.get("estimated_value", 0.0) for p in pending),
                    "prompt": (
                        f"Approve {len(pending)} x {action}? "
                        f"Resume with Command(resume={{'granted': true, "
                        f"'decided_by': 'you'}})."
                    ),
                }
            )

        if isinstance(decision, dict):
            granted = bool(decision.get("granted", False))
            decided_by = str(decision.get("decided_by", "operator"))
            comment = str(decision.get("comment", ""))
        else:
            granted, decided_by, comment = bool(decision), "operator", ""

        decided: list[dict[str, Any]] = []
        actions: list[dict[str, Any]] = []
        side_events: list[dict[str, Any]] = []
        for proposal in pending:
            record = dict(proposal)
            record["status"] = "approved" if granted else "rejected"
            record["decided_by"] = decided_by
            record["comment"] = comment
            decided.append(record)
            if not granted:
                continue
            result = executor(state, proposal)
            side_events.extend(result.pop("events", []))
            actions.append({**result, "action": action, "decided_by": decided_by})

        update: dict[str, Any] = {
            "proposals": decided,
            "approval": decided[-1],
            "events": side_events,
        }
        if granted:
            update["actions"] = actions
        else:
            update["errors"] = [f"{action} rejected by {decided_by}: {comment}"]
        return update

    approval_node.__name__ = f"approve_{action}"
    return approval_node


def propose_node(
    action: str,
    *,
    proposing_agent: str = "v2-agent",
    parameters_from: Callable[[State], dict[str, Any]],
    reason_from: Callable[[State], str],
    estimated_value_from: Callable[[State], float] | None = None,
) -> Callable[[State], dict[str, Any]]:
    """Create a node that records a proposal into state for a later approval node."""

    def node(state: State) -> dict[str, Any]:
        proposal = make_proposal(
            state,
            action=action,
            parameters=parameters_from(state),
            reason=reason_from(state),
            proposing_agent=proposing_agent,
            estimated_value=(estimated_value_from(state) if estimated_value_from else 0.0),
        )
        proposal["status"] = "pending"
        return {"proposals": [proposal]}

    node.__name__ = f"propose_{action}"
    return node


__all__ = ["audit", "make_approval_node", "make_proposal", "propose_node"]
