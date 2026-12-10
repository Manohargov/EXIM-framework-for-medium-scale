"""The v2 state: one typed notebook passed between every node.

This is the most important file in v2. In v1, coordination happened implicitly
through an event bus: an agent received an ``Event``, did work, and *published*
new events. Information was scattered across ``_pending`` dicts, ``DocumentSession``
workdirs, and the event log.

In v2 there is a single ``EcomopsState`` object. Every node:

1. **reads** whatever it needs from the state,
2. returns a **partial dict of updates** (only the keys it changed), and
3. LangGraph **merges** those updates back into the notebook before the next node.

The two rules to remember:

* A plain field is **overwritten** by the node's update.
* A field wrapped in ``Annotated[..., reducer]`` is **merged** by the reducer.
  ``add_messages`` appends chat messages; :func:`append` generalizes that to
  audit events, proposals and actions.

Because every graph in v2 uses the same state schema, subgraphs can be dropped
into a parent graph without any adapter — they simply read and write the same
notebook.
"""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


def append(left: list[Any] | None, right: list[Any] | None) -> list[Any]:
    """Reducer that concatenates a node's update onto the existing list.

    Contrast with the default behaviour: without a reducer, ``{"events": [x]}``
    would *replace* the event trail. With ``Annotated[list, append]`` it adds to it.
    """
    return list(left or []) + list(right or [])


def upsert_proposals(
    left: list[dict[str, Any]] | None, right: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Keyed reducer: a decision replaces the pending copy of the same proposal.

    Without this, an audit trail of proposals would keep both the ``pending`` and
    the ``approved`` copies, and ``status == "pending"`` would lie.
    """
    items = {p["proposal_id"]: p for p in (left or [])}
    for proposal in right or []:
        items[proposal["proposal_id"]] = proposal
    return list(items.values())


class EcomopsState(TypedDict, total=False):
    """The shared state notebook for every v2 graph.

    ``total=False`` makes every key optional at construction time, so a graph can
    be invoked with just the fields it needs (e.g. the document graph only needs
    ``doc_path`` and ``user_email``).
    """

    # ---- conversation + audit -------------------------------------------------
    messages: Annotated[list[AnyMessage], add_messages]
    """Chat history. ``add_messages`` appends and deduplicates by message id."""

    events: Annotated[list[dict[str, Any]], append]
    """Audit trail: one dict per domain event, mirroring v1's bus publications."""

    errors: Annotated[list[str], append]
    """Actionable errors, accumulated rather than replaced."""

    # ---- customer requirements ------------------------------------------------
    request_text: str
    customer_id: str
    intent: dict[str, Any] | None
    """LLM-extracted intent: intent_type, items, destination, urgency, ..."""

    items: list[dict[str, Any]]
    """Catalogue-resolved purchase lines (sku, product_name, quantity, ...)."""

    unresolved: list[str]
    """Queries that could not be matched to the catalogue."""

    clarification: str | None
    needs_clarification: bool
    clarification_rounds: int
    """Guard against an infinite ask loop; bounded by ``V2Config``."""

    llm_backend: str | None
    """Which backend produced the last LLM result (model vs rule-based)."""

    # ---- clearance ------------------------------------------------------------
    demand: Annotated[list[dict[str, Any]], append]
    """Demand signals emitted for resolved purchase lines."""

    workflow: str | None
    """Top-level entry choice: customer | overstock | document | exception."""

    route_context: dict[str, Any]
    """Scratch data passed from a planning node to its propose node."""

    overstock: list[dict[str, Any]]
    strategies: Annotated[list[dict[str, Any]], append]
    analysis: dict[str, Any] | None
    strategy: dict[str, Any] | None
    markdown: float

    # ---- approval gate --------------------------------------------------------
    proposals: Annotated[list[dict[str, Any]], upsert_proposals]
    """Actions waiting for / decided by a human (keyed by ``proposal_id``)."""

    approval: dict[str, Any] | None
    """The most recent ``Command(resume=...)`` decision."""

    actions: Annotated[list[dict[str, Any]], append]
    """Side effects actually executed after approval."""

    # ---- transit --------------------------------------------------------------
    shipment: dict[str, Any] | None
    shipments: Annotated[list[dict[str, Any]], append]
    exception: dict[str, Any] | None
    exception_resolution: dict[str, Any] | None
    exceptions: Annotated[list[dict[str, Any]], append]
    plan: dict[str, Any] | None
    notice: str | None

    # ---- returns --------------------------------------------------------------
    return_assessment: dict[str, Any] | None
    return_context: dict[str, Any]
    reservations: Annotated[list[dict[str, Any]], append]
    discounts: Annotated[list[dict[str, Any]], append]

    # ---- document intake ------------------------------------------------------
    doc_path: str | None
    doc_filename: str | None
    doc_user: str | None
    doc_workdir: str | None
    doc_job: dict[str, Any] | None
    """JSON round-trip of the Pydantic ``DocJob`` (safe to checkpoint)."""

    doc_raw: dict[str, Any] | None
    """JSON round-trip of ``ExtractedDoc``, needed by the fill node."""

    doc_summary: dict[str, Any]
    doc_answers_text: str
    doc_questions: list[str]
    doc_rounds: int
    doc_mode: str
    doc_output: str | None

    # ---- routing / termination ------------------------------------------------
    route: str | None
    """The conditional-edge decision computed by ``choose_route`` nodes."""

    done: bool
    """Set by terminal nodes so the parent orchestrator can stop."""


# A short alias used throughout the graphs. Keeping one name makes it obvious
# that all subgraphs share exactly the same state shape.
State = EcomopsState

__all__ = ["EcomopsState", "State", "add_messages", "append", "upsert_proposals"]
