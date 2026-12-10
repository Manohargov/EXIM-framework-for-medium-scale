"""Small CLI that demonstrates state, graphs, loops and human-in-the-loop.

Run from the repo root:

```bash
.venv/bin/python -m ecomops_v2.cli demo --auto
.venv/bin/python -m ecomops_v2.cli customer "2 olive oil to Berlin" --auto
```
"""

from __future__ import annotations

import typer
from rich.console import Console

from .config import V2Config
from .system import V2System

app = typer.Typer(help="MSM v2 — LangGraph orchestration demo")
console = Console()


def _system(auto: bool) -> V2System:
    return V2System(config=V2Config(approval_mode="auto" if auto else "interrupt"))


def _resume_any(v2: V2System, thread: str, payload: dict) -> None:
    """Answer whichever kind of gate is paused (approval or clarification)."""
    if payload.get("type") == "clarification":
        value = "wireless bluetooth earbuds"
    elif payload.get("type") == "document-questions":
        value = "\n".join(f"{q.split(' — ')[0]}=SKU-1001" for q in payload.get("questions", []))
    else:
        value = {"granted": True, "decided_by": "md@msm.local"}
    v2.resume(value, thread_id=thread)


def _show(title: str, state: dict) -> None:
    console.rule(title)
    console.print(f"intent      : {(state.get('intent') or {}).get('intent_type')}")
    console.print(f"items       : {[i.get('sku') for i in state.get('items', [])]}")
    console.print(f"demand      : {len(state.get('demand', []))} signal(s)")
    console.print(f"proposals   : {[p['action'] for p in state.get('proposals', [])]}")
    console.print(f"actions     : {[a.get('action') or a.get('status') for a in state.get('actions', [])]}")
    console.print(f"shipment    : {(state.get('shipment') or {}).get('shipment_id')}")
    console.print(f"events      : {len(state.get('events', []))}")
    console.print(f"errors      : {state.get('errors', [])}")
    pending = [p["action"] for p in state.get("proposals", []) if p.get("status") == "pending"]
    if pending:
        console.print(f"[yellow]paused for approval: {pending}[/yellow]")


@app.command()
def customer(
    request: str = "2 wireless bluetooth earbuds to Berlin, urgent",
    *,
    customer_id: str = "demo@msm.local",
    auto: bool = True,
    thread: str = "cli-customer",
) -> None:
    """Run one customer request through the whole operations graph."""
    v2 = _system(auto)
    v2.run_customer_request(customer_id, request, thread_id=thread)

    # With approval_mode="interrupt" the first invoke pauses at the first gate.
    paused = v2.interrupts(thread_id=thread)
    while paused:
        payload = paused[0]
        console.print(f"[yellow]interrupt: {payload.get('action') or payload.get('type')}[/yellow]")
        _resume_any(v2, thread, payload)
        paused = v2.interrupts(thread_id=thread)

    _show("customer workflow", v2.state(thread_id=thread))


@app.command()
def demo(*, auto: bool = True, thread: str = "cli-demo") -> None:
    """Run three workflows and print the audit trail length of each."""
    v2 = _system(auto)
    # Purchase and return share a thread so the return can find the shipment
    # created by the purchase flow — that is the whole point of a stateful graph.
    flow_thread = f"{thread}-flow"
    scenarios = [
        ("purchase", "20 wireless bluetooth earbuds to Berlin", flow_thread),
        ("overstock", None, f"{thread}-overstock"),
        ("return", "return the damaged wireless bluetooth earbuds", flow_thread),
    ]
    for name, request, scenario_thread in scenarios:
        if request is not None:
            v2.run_customer_request("demo@msm.local", request, thread_id=scenario_thread)
        else:
            v2.run_overstock(thread_id=scenario_thread)
        while v2.interrupts(thread_id=scenario_thread):
            _resume_any(v2, scenario_thread, v2.interrupts(thread_id=scenario_thread)[0])
        state = v2.state(thread_id=scenario_thread)
        console.print(f"[bold]{name}[/bold]: {len(state.get('events', []))} events, "
                      f"{len(state.get('actions', []))} actions")

    console.print("\n[green]Tip:[/green] use --no-auto to see the graph pause at every approval.")


@app.command()
def document(path: str, *, thread: str = "cli-document") -> None:
    """Start a document job and answer its questions in the same process.

    ``MemorySaver`` is in-process, so the ask/resume loop must stay in one run.
    Swap in ``SqliteSaver`` (via ``V2System(checkpointer=...)``) for cross-process
    jobs — that is the only change needed.
    """
    v2 = _system(True)
    state = v2.run_document(path, thread_id=thread)
    while v2.interrupts(thread_id=thread):
        console.print(v2.interrupts(thread_id=thread)[0].get("message"))
        text = typer.prompt("answers (one key=value per line, or 'done')")
        if text.strip().lower() in {"done", "exit", "q"}:
            break
        state = v2.resume(text, thread_id=thread)
    _show("document workflow", v2.state(thread_id=thread))
    if state.get("doc_output"):
        console.print(f"[green]output: {state['doc_output']}[/green]")


if __name__ == "__main__":
    app()
