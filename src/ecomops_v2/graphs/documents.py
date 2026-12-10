"""Document intake graph — extract → classify → resolve → ask → fill → deliver.

v1 implemented this as ``DocumentSession`` plus straight-line calls in
``pipeline.py``; the human ask loop lived in Streamlit's ``session_state``. v2
makes the loop explicit: an ``interrupt()`` node pauses the graph, and a
conditional edge sends it back for another resolution round.

The ``DocJob`` and ``ExtractedDoc`` Pydantic models are stored in state as JSON
(``model_dump(mode="json")``) and rebuilt with ``model_validate`` in each node.
That keeps the notebook checkpoint-safe — no Python objects hidden outside state.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ecomops.documents.classify import attach_boxes, classify, extract_fields
from ecomops.documents.events import DocumentFieldsResolved, DocumentFilled, DocumentUploaded
from ecomops.documents.extract import extract
from ecomops.documents.fill import fill as fill_document
from ecomops.documents.pipeline import (
    MAX_PAGES,
    DocumentSession,
    make_workdir,
    message as review_message,
    questions,
    validate,
)
from ecomops.documents.resolve import apply_answers, parse_answers, resolve
from ecomops.documents.schema import DocJob, ExtractedDoc

from ..config import V2Config
from ..state import State
from ._shared import as_json, audit


def _safe_name(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).name).strip("._") or "document"
    return stem[:80]


def _json_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Keep only JSON-safe parts of v1's resolver summary."""
    keys = ("known", "total", "sources", "classification", "evidence")
    return {key: summary[key] for key in keys if key in summary}


def _fields_resolved(system: Any, state: State, job: DocJob, summary: dict[str, Any]) -> dict[str, Any]:
    event = DocumentFieldsResolved(
        job_id=job.id,
        filename=job.filename,
        doc_type=job.doc_type.value,
        known=summary.get("known", 0),
        total=summary.get("total", len(job.fields)),
        asked=[f.key for f in job.blocking],
        sources=summary.get("sources", {}),
        source="ecomops_v2.documents",
    )
    return {"events": [audit(event)]}


def build_document_graph(
    system: Any,
    user: Any,
    config: V2Config | None = None,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
) -> Any:
    """Compile the document-intake subgraph with a human answer loop."""
    config = config or V2Config()

    def open_document(state: State) -> dict[str, Any]:
        path = Path(state["doc_path"])
        validate(path)
        folder = Path(state["doc_workdir"]) if state.get("doc_workdir") else make_workdir()
        doc = extract(path, workdir=folder)
        if doc.page_count > MAX_PAGES:
            raise ValueError(f"{doc.page_count} pages exceeds the {MAX_PAGES}-page limit")

        classification = classify(doc.text)
        fields = extract_fields(doc.text, classification.doc_type)
        attach_boxes(fields, doc.pages)
        job = DocJob(
            id=f"doc-{doc.sha256[:10]}",
            filename=_safe_name(state.get("doc_filename") or path.name),
            sha256=doc.sha256,
            kind=doc.kind,
            doc_type=classification.doc_type,
            pages=doc.page_count,
            fields=fields,
        )
        summary = _json_summary(resolve(system, user, job))

        uploaded = DocumentUploaded(
            job_id=job.id,
            filename=job.filename,
            sha256=doc.sha256,
            kind=doc.kind.value,
            pages=doc.page_count,
            doc_type=job.doc_type.value,
            doc_confidence=round(classification.confidence, 2),
            uploaded_by=user.email,
            source="ecomops_v2.documents",
        )
        return {
            "doc_job": as_json(job),
            "doc_raw": as_json(doc),
            "doc_workdir": str(folder),
            "doc_summary": summary,
            "doc_questions": questions(job, config.max_questions),
            "doc_mode": state.get("doc_mode", "original"),
            "events": [audit(uploaded), _fields_resolved(system, state, job, summary)["events"][0]],
            "messages": [AIMessage(content=f"Opened {job.filename}: {job.doc_type.label}.")],
        }

    def ask_or_fill(state: State) -> str:
        job = DocJob.model_validate(state["doc_job"])
        rounds = state.get("doc_rounds", 0)
        if job.blocking and rounds < config.max_document_rounds:
            return "ask"
        return "fill"

    def ask_operator(state: State) -> dict[str, Any]:
        """Human-in-the-loop: show the review table and collect batched answers."""
        job = DocJob.model_validate(state["doc_job"])
        doc = ExtractedDoc.model_validate(state["doc_raw"])
        session = DocumentSession(
            job=job,
            doc=doc,
            workdir=Path(state["doc_workdir"]),
            summary=state.get("doc_summary", {}),
        )
        answer = interrupt(
            {
                "type": "document-questions",
                "message": review_message(session),
                "questions": questions(job, config.max_questions),
                "prompt": "Reply one per line, e.g. sku=SKU-1001 — or sku= to leave it blank. "
                "Resume with Command(resume='sku=SKU-1001').",
            }
        )
        text = answer if isinstance(answer, str) else str(answer.get("answers", ""))
        return {
            "doc_answers_text": text,
            "doc_rounds": state.get("doc_rounds", 0) + 1,
            "messages": [AIMessage(content=f"Operator answers: {text}")],
        }

    def apply_and_resolve(state: State) -> dict[str, Any]:
        job = DocJob.model_validate(state["doc_job"])
        answers = parse_answers(state.get("doc_answers_text", ""), job)
        updated = apply_answers(user, job, answers)
        summary = _json_summary(resolve(system, user, job))
        update: dict[str, Any] = {
            "doc_job": as_json(job),
            "doc_summary": summary,
            "doc_questions": questions(job, config.max_questions),
        }
        if updated:
            update.update(_fields_resolved(system, state, job, summary))
        return update

    def fill(state: State) -> dict[str, Any]:
        job = DocJob.model_validate(state["doc_job"])
        doc = ExtractedDoc.model_validate(state["doc_raw"])
        target = Path(state["doc_workdir"]) / f"{job.id}-filled.pdf"
        filled = fill_document(
            doc, job, target, mode=state.get("doc_mode", "original"),
            workdir=Path(state["doc_workdir"]),
        )
        job.status = "filled"
        job.output_path = filled
        event = DocumentFilled(
            job_id=job.id,
            filename=job.filename,
            doc_type=job.doc_type.value,
            mode=state.get("doc_mode", "original"),
            output=str(filled),
            fields_filled=sum(1 for f in job.fields if (f.answer or "").strip()),
            fields_unknown=[f.key for f in job.fields if not (f.answer or "").strip()],
            filled_by=user.email,
            source="ecomops_v2.documents",
        )
        return {
            "doc_job": as_json(job),
            "doc_output": str(filled),
            "done": True,
            "events": [audit(event)],
            "messages": [AIMessage(content=f"Filled document ready: {filled}")],
        }

    builder = StateGraph(State)
    builder.add_node("open_document", open_document)
    builder.add_node("ask_operator", ask_operator)
    builder.add_node("apply_and_resolve", apply_and_resolve)
    builder.add_node("fill", fill)

    builder.add_edge(START, "open_document")
    builder.add_conditional_edges(
        "open_document", ask_or_fill, {"ask": "ask_operator", "fill": "fill"}
    )
    builder.add_edge("ask_operator", "apply_and_resolve")
    builder.add_conditional_edges(
        "apply_and_resolve", ask_or_fill, {"ask": "ask_operator", "fill": "fill"}
    )
    builder.add_edge("fill", END)
    return builder.compile(checkpointer=checkpointer)


__all__ = ["build_document_graph"]
