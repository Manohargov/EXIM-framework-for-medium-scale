"""LangGraph graphs for v2.

Each module exposes a ``build_*_graph(...)`` factory returning a compiled
``StateGraph``. All graphs share :class:`ecomops_v2.state.EcomopsState`, which is
what lets us compose them as subgraphs in ``operations.py``.
"""
