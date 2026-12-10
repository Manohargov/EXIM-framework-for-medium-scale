"""Tests for the v2 LangGraph framework.

These tests double as executable documentation of the three core ideas:
reducers (state), conditional edges/loops (graph), and interrupt/resume.
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

from ecomops_v2.config import V2Config
from ecomops_v2.state import EcomopsState, append
from ecomops_v2.system import V2System

PURCHASE = "20 wireless bluetooth earbuds to Berlin"
UNMATCHED = "2 peanut butter"
PO_FIXTURE = "tests/fixtures/documents/purchase_order.pdf"


def _auto() -> V2System:
    return V2System(config=V2Config(approval_mode="auto"))


# --------------------------------------------------------------------------- #
# 1. State: reducers decide how updates merge
# --------------------------------------------------------------------------- #

def test_reducers_append_vs_overwrite() -> None:
    class S(TypedDict):
        log: Annotated[list[str], append]
        head: str

    def first(_: S) -> dict:
        return {"log": ["a"], "head": "first"}

    def second(_: S) -> dict:
        return {"log": ["b"], "head": "second"}

    builder = StateGraph(S)
    builder.add_node("first", first)
    builder.add_node("second", second)
    builder.add_edge(START, "first")
    builder.add_edge("first", "second")
    builder.add_edge("second", END)
    result = builder.compile().invoke({})

    assert result["log"] == ["a", "b"]   # accumulated
    assert result["head"] == "second"    # overwritten


def test_state_fields_are_json_safe() -> None:
    keys = set(EcomopsState.__annotations__)
    assert {"messages", "events", "intent", "proposals", "doc_job"} <= keys


# --------------------------------------------------------------------------- #
# 2. Graph: nodes, conditional edges, loops
# --------------------------------------------------------------------------- #

def test_purchase_flow_auto_approved() -> None:
    v2 = _auto()
    state = v2.run_customer_request("demo@msm.local", PURCHASE, thread_id="t-purchase")

    assert state["intent"]["intent_type"] == "purchase"
    assert state["items"][0]["sku"] == "SKU-1001"
    assert state["demand"]
    actions = [a["action"] for a in state["actions"]]
    assert "reserve_stock" in actions
    assert "apply_discount" in actions
    assert "dispatch_shipment" in actions
    assert state["shipment"]["shipment_id"].startswith("SHP-")
    assert state["errors"] == []


def test_stream_visits_subgraphs() -> None:
    v2 = _auto()
    names = []
    for update in v2.stream(
        {"workflow": "customer", "customer_id": "demo", "request_text": PURCHASE},
        thread_id="t-stream",
    ):
        names.extend(update.keys())
    assert {"customer", "clearance", "transit"} <= set(names)


def test_clarification_loop_resumes_with_product_name() -> None:
    v2 = _auto()
    state = v2.run_customer_request("demo@msm.local", UNMATCHED, thread_id="t-clarify")
    interrupts = v2.interrupts(thread_id="t-clarify")

    assert len(interrupts) == 1
    assert interrupts[0]["type"] == "clarification"

    state = v2.resume("wireless bluetooth earbuds", thread_id="t-clarify")
    assert state["items"][0]["sku"] == "SKU-1001"
    assert state["demand"]
    assert v2.interrupts(thread_id="t-clarify") == []


# --------------------------------------------------------------------------- #
# 3. Human in the loop: interrupt / Command(resume=...)
# --------------------------------------------------------------------------- #

def test_approval_gates_pause_and_resume() -> None:
    v2 = V2System(config=V2Config(approval_mode="interrupt"))
    v2.run_customer_request("demo@msm.local", PURCHASE, thread_id="t-approval")

    seen = []
    for _ in range(3):
        interrupts = v2.interrupts(thread_id="t-approval")
        assert interrupts, "expected the graph to pause at an approval gate"
        seen.append(interrupts[0]["action"])
        v2.resume({"granted": True, "decided_by": "md@msm.local"}, thread_id="t-approval")

    assert seen == ["reserve_stock", "apply_discount", "dispatch_shipment"]
    state = v2.state(thread_id="t-approval")
    assert state["shipment"]["shipment_id"].startswith("SHP-")
    assert v2.interrupts(thread_id="t-approval") == []


def test_rejected_proposal_records_error() -> None:
    v2 = V2System(config=V2Config(approval_mode="interrupt"))
    v2.run_customer_request("demo@msm.local", PURCHASE, thread_id="t-reject")
    # Reject every gate; subgraph writes reach the parent state once it finishes.
    while v2.interrupts(thread_id="t-reject"):
        v2.resume({"granted": False, "decided_by": "md", "comment": "too costly"},
                  thread_id="t-reject")
    state = v2.state(thread_id="t-reject")
    assert any("rejected" in e for e in state["errors"])
    assert any(p["status"] == "rejected" for p in state["proposals"])
    assert state["actions"] == []


# --------------------------------------------------------------------------- #
# 4. Document subgraph with its own ask loop
# --------------------------------------------------------------------------- #

def test_document_flow_finishes() -> None:
    v2 = _auto()
    state = v2.run_document(PO_FIXTURE, thread_id="t-doc")
    assert state["doc_output"]
    assert state["doc_job"]["status"] == "filled"
    assert any(e.get("action") or e.get("doc_type") for e in state["events"])


def test_document_ask_loop(monkeypatch) -> None:
    import ecomops_v2.graphs.documents as docmod
    from ecomops.documents.schema import FieldStatus

    real_resolve = docmod.resolve
    calls = {"n": 0}

    def resolve_with_one_gap(system, user, job):
        calls["n"] += 1
        summary = real_resolve(system, user, job)
        if calls["n"] == 1 and job.fields:
            job.fields[0].resolved = None
            job.fields[0].status = FieldStatus.MISSING
            summary["known"] = summary.get("known", 1) - 1
        return summary

    monkeypatch.setattr(docmod, "resolve", resolve_with_one_gap)

    v2 = V2System(config=V2Config(approval_mode="auto"))
    # The graph factory closes over ``resolve`` at build time, so rebuild it with
    # the patched function and rewire the parent's document node.
    v2.document_graph = docmod.build_document_graph(v2.system, v2.user, v2.config)
    v2.graph = __import__(
        "ecomops_v2.graphs.operations", fromlist=["build_operations_graph"]
    ).build_operations_graph(
        v2.system,
        {
            "customer": v2.customer_graph,
            "clearance": v2.clearance_graph,
            "transit": v2.transit_graph,
            "returns": v2.returns_graph,
            "documents": v2.document_graph,
        },
        v2.config,
        checkpointer=v2.checkpointer,
    )

    state = v2.run_document(PO_FIXTURE, thread_id="t-doc-ask")
    interrupts = v2.interrupts(thread_id="t-doc-ask")
    assert interrupts and interrupts[0]["type"] == "document-questions"
    answers = "\n".join(f"{q.split(' — ')[0]}=SKU-1001" for q in interrupts[0]["questions"])
    state = v2.resume(answers, thread_id="t-doc-ask")

    assert state["doc_output"]
    assert state["doc_rounds"] == 1
    assert v2.interrupts(thread_id="t-doc-ask") == []
