"""Configuration for the v2 LangGraph framework.

Kept deliberately small: the domain's real policy lives in ``ecomops.policy``
(which v2 reuses unchanged). These knobs only control graph execution.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class V2Config:
    """Execution settings for v2 graphs."""

    match_threshold: float = 0.25
    """Minimum catalogue similarity accepted by the customer-intent node."""

    max_clarification_rounds: int = 3
    """How many times the intent node may ask a human before it gives up."""

    max_document_rounds: int = 5
    """How many answer rounds the document graph may take."""

    max_questions: int = 5
    """Questions shown per human interrupt."""

    recursion_limit: int = 80
    """LangGraph step budget per ``invoke``/``stream`` call."""

    checkpointer: str = "memory"
    """``"memory"`` for an in-process MemorySaver, ``"null"`` for no memory."""

    sqlite_path: str = "ecomops_v2.db"
    """Used only if a future SqliteSaver checkpointer is selected."""

    approval_mode: str = "interrupt"
    """``"interrupt"`` = true human-in-the-loop; ``"auto"`` = approve everything
    (useful for unattended demos and tests)."""
