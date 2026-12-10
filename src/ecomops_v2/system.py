"""V2System — the composition root for the LangGraph version.

v1's ``EcomopsSystem`` wired the bus, agents, approval gate and LLM. V2System
does the same job for v2: it owns the v1 *domain* object (reused unchanged),
builds every subgraph, compiles the top-level operations graph with a
checkpointer, and exposes a small API for running and resuming workflows.

The public surface deliberately mirrors LangGraph's own: ``invoke``, ``stream``,
``resume`` and ``get_state`` (exposed as ``state``). Once you know LangGraph, you
already know V2System.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from ecomops.auth import Role, demo_user
from ecomops.system import EcomopsSystem, build_system

from .config import V2Config
from .graphs.clearance import build_clearance_graph
from .graphs.customer import build_customer_graph
from .graphs.documents import build_document_graph
from .graphs.operations import build_operations_graph
from .graphs.returns import build_returns_graph
from .graphs.transit import build_transit_graph
from .state import State


class V2System:
    """Compose the v1 domain with v2's LangGraph orchestration."""

    def __init__(
        self,
        system: EcomopsSystem | None = None,
        *,
        user: Any | None = None,
        config: V2Config | None = None,
        checkpointer: Any | None = None,
    ) -> None:
        self.system: EcomopsSystem = system or build_system()
        self.user = user or demo_user(Role.MD)
        self.config = config or V2Config()
        self.checkpointer = checkpointer or MemorySaver()
        auto = self.config.approval_mode == "auto"

        # Subgraphs are compiled without their own checkpointer: the parent
        # graph checkpoints the whole notebook, including subgraph state.
        self.customer_graph = build_customer_graph(self.system, self.config)
        self.clearance_graph = build_clearance_graph(
            self.system, self.config, auto_approve=auto
        )
        self.transit_graph = build_transit_graph(
            self.system, self.config, auto_approve=auto
        )
        self.returns_graph = build_returns_graph(
            self.system, self.config, auto_approve=auto
        )
        self.document_graph = build_document_graph(self.system, self.user, self.config)

        self.graph = build_operations_graph(
            self.system,
            {
                "customer": self.customer_graph,
                "clearance": self.clearance_graph,
                "transit": self.transit_graph,
                "returns": self.returns_graph,
                "documents": self.document_graph,
            },
            self.config,
            checkpointer=self.checkpointer,
        )

    # --------------------------------------------------------------- low level

    def _config(self, thread_id: str | None) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id or "default"}}

    def invoke(
        self, initial: State | None = None, *, thread_id: str | None = None
    ) -> dict[str, Any]:
        """Run the compiled graph with ``recursion_limit`` from ``V2Config``."""
        config = self._config(thread_id)
        config["recursion_limit"] = self.config.recursion_limit
        return self.graph.invoke(initial or {}, config=config)

    def stream(
        self, initial: State | None = None, *, thread_id: str | None = None
    ) -> Iterator[tuple[str, Any]]:
        """Yield ``(node_name, update)`` after every node — great for demos/tests."""
        config = self._config(thread_id)
        config["recursion_limit"] = self.config.recursion_limit
        return self.graph.stream(initial or {}, config=config, stream_mode="updates")

    def resume(self, value: Any, *, thread_id: str | None = None) -> dict[str, Any]:
        """Resume a paused graph (approval or document question)."""
        config = self._config(thread_id)
        config["recursion_limit"] = self.config.recursion_limit
        return self.graph.invoke(Command(resume=value), config=config)

    def state(self, *, thread_id: str | None = None) -> dict[str, Any]:
        """Read the current checkpointed state without running anything."""
        return dict(self.graph.get_state(self._config(thread_id)).values)

    def interrupts(self, *, thread_id: str | None = None) -> list[Any]:
        """Return the payloads (not the ``Interrupt`` wrappers) of paused gates."""
        return [item.value for item in self.graph.get_state(self._config(thread_id)).interrupts]

    # ------------------------------------------------------------- workflows

    def run_customer_request(
        self,
        customer_id: str,
        request_text: str,
        *,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        """Full customer → clearance → transit (or returns) workflow."""
        return self.invoke(
            {
                "workflow": "customer",
                "customer_id": customer_id,
                "request_text": request_text,
            },
            thread_id=thread_id,
        )

    def run_overstock(
        self, *, thread_id: str | None = None, initial: State | None = None
    ) -> dict[str, Any]:
        """Proactive clearance flow driven by inventory age/stock."""
        state: dict[str, Any] = dict(initial or {})
        state["workflow"] = "overstock"
        return self.invoke(state, thread_id=thread_id)

    def run_document(
        self, path: str, *, thread_id: str | None = None, filename: str | None = None
    ) -> dict[str, Any]:
        """Start the document workflow; it will pause for missing fields."""
        return self.invoke(
            {"workflow": "document", "doc_path": path, "doc_filename": filename,
             "doc_user": self.user.email},
            thread_id=thread_id,
        )

    def run_exception(
        self,
        shipment_id: str,
        exception: str,
        detail: str = "",
        *,
        shipment: dict[str, Any] | None = None,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        """Start the carrier-exception branch."""
        state: dict[str, Any] = {"workflow": "exception"}
        state["exception"] = {
            "shipment_id": shipment_id,
            "exception": exception,
            "detail": detail,
        }
        if shipment:
            state["shipment"] = shipment
        return self.invoke(state, thread_id=thread_id)


__all__ = ["V2System"]
