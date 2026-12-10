# MSM v2 — the same domain, orchestrated by LangGraph

This package is a **version 2** of the MSM operations framework. It is a parallel
implementation: `src/ecomops/` (v1) is untouched and still runs. v2 borrows v1's
*domain* code (LLM rules, catalogue, PDF extraction/fill, auth) but replaces its
*orchestration* with LangGraph.

> If you are new to LangGraph, read `state.py` first, then `graphs/customer.py`,
> then `graphs/operations.py`. Those three files show all the core ideas.

---

## The two ideas, applied here

### 1. State is one notebook

v1 scattered the work across an event history, per-agent `_pending` dicts, a
`DocumentSession` object and a Streamlit `session_state`. v2 has one typed
notebook: [`state.py`](state.py) → `EcomopsState`.

```python
class EcomopsState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]   # append
    events:   Annotated[list[dict], append]               # append
    intent:   dict | None                                  # overwrite
    ...
```

Every node returns **only what it changed**:

```python
def capture_intent(state: EcomopsState) -> dict:
    data, backend = await_sync(ask_llm(system.llm, task="capture_intent", ...))
    return {"intent": data, "events": [audit(event)]}
```

Nodes are synchronous so the whole app is drivable with ``graph.invoke`` from
the CLI, tests and Streamlit. v1's LLM is async; ``await_sync`` in
``graphs/_shared.py`` is the tiny bridge (it runs the coroutine in a fresh event
loop, in a worker thread if one is already running).

LangGraph merges that dict into the notebook before calling the next node.
Fields with a reducer accumulate (``append`` for events/actions,
``upsert_proposals`` for keyed decisions); fields without one are overwritten.
That one rule explains all data flow in this package.

### 2. Graph is the control flow

v1's flow lived in `Agent.handle` + `EventBus.drain` + `pipeline.py`. v2's flow
is explicit:

```
START ──▶ capture_intent ──▶ match_catalogue ──┬──(unmatched)──▶ ask_human ──┐
                                               │                            │
                                               └──(matched)────▶ emit_demand │
                                                                     │       │
                                                                     └───────┘ (loop back)
                                                                             │
                                                                             ▼
                                                                     clearance subgraph
                                                                             │
                                                          ┌──────────────────┼──────────────┐
                                                          ▼                  ▼              ▼
                                                   transit subgraph   returns subgraph   documents subgraph
                                                          └──────────────────┼──────────────┘
                                                                             ▼
                                                                            END
```

- Nodes are plain functions.
- Edges say what runs next.
- **Conditional edges** inspect state and choose a branch — that is how the
  "loop back and ask a human" behaviour works.
- Subgraphs are just compiled graphs used as nodes, because they share the same
  state schema.

### 3. Human in the loop = `interrupt()`

v1: `ActionProposed → ApprovalRequested → operator → ApprovalDecision →
ActionApproved → act()`. v2: a node calls

```python
decision = interrupt({"action": action, "parameters": parameters, ...})
```

LangGraph checkpoints the graph and returns control to the caller. The operator
resumes with:

```python
graph.invoke(Command(resume={"granted": True, "decided_by": "md@msm.local"}),
             config={"configurable": {"thread_id": "job-42"}})
```

The node is replayed from the checkpoint; this time `interrupt()` returns the
resume value and the node continues into `executor`. The same mechanism powers
the document "what are the missing fields?" questions.

### 4. Memory = checkpointer

`V2System` compiles every graph with a `MemorySaver`. A `thread_id` identifies a
conversation/job. Interrupts, approvals and document answers all survive across
process calls because they are stored in the checkpoint, not in a local variable.

---

## v1 → v2 concept map

| v1 concept | v2 equivalent |
|---|---|
| `EventBus.publish` + `drain` | state update + edge |
| `Agent.react(event)` | node function `(state) -> update` |
| `Agent.propose` / `on_approved` / `act` | `propose_node` + `make_approval_node` |
| `ActionProposed` / `ApprovalRequested` / `ApprovalDecision` | one `interrupt()` payload + `Command(resume=...)` |
| `Agent._pending` dict | proposal dict inside checkpointed state |
| `DocumentSession` + `pipeline.py` state machine | `documents` subgraph with an `interrupt()` ask-loop |
| `bus.history` | `state["events"]` (plus optional bus audit mirroring) |
| `EcomopsSystem` composition root | `V2System` composition root |
| `st.session_state["doc_session"]` | `thread_id` + checkpointer |
| rule-based LLM fallback | reused unchanged from `ecomops.llm` |

---

## Package layout

```
src/ecomops_v2/
├── __init__.py        package docstring
├── config.py          V2Config knobs
├── state.py           EcomopsState + reducers  ← START HERE
├── system.py          V2System composition root + public API
├── cli.py             runnable demo / CLI
├── graphs/
│   ├── approval.py    reusable propose → interrupt → execute nodes
│   ├── customer.py    intent → catalogue match → clarification loop
│   ├── clearance.py   overstock → strategy → discount approval
│   ├── transit.py     shipment → exception → resolution approval
│   ├── returns.py     assessment → refund/replacement approval
│   ├── documents.py   extract → classify → resolve → ask → fill
│   └── operations.py  top-level orchestrator using all subgraphs
└── README.md          this file
```

## Running it

See [`cli.py`](cli.py) and the test suite `tests/test_v2.py`. From the repo root:

```bash
.venv/bin/python -m ecomops_v2.cli demo
.venv/bin/python -m pytest -q tests/test_v2.py
```
