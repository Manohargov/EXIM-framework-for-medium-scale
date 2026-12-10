"""ecomops v2 — the same MSM operations domain, orchestrated with LangGraph.

This package is a **parallel implementation** of :mod:`ecomops`. Nothing in v1
was changed or removed: the event bus, the agents, the document pipeline and the
Streamlit console are all still there.

v2 replaces v1's hand-written orchestration (``Agent.handle`` + ``EventBus`` +
``pipeline.py``) with LangGraph's core abstractions:

* **State** — one typed ``EcomopsState`` notebook that travels through every node.
* **Graph** — ``StateGraph`` s built from nodes and (conditional) edges.
* **Human in the loop** — ``interrupt()`` for approvals and document questions.
* **Memory** — a checkpointer so a paused graph can be resumed with ``Command``.

Read ``src/ecomops_v2/README.md`` for the state → graph mental model and a
side-by-side map of v1 concepts to v2 equivalents.
"""

__version__ = "0.2.0"
