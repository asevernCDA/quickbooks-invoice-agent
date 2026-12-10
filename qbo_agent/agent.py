"""The drafting agent: Claude reads one job ticket and proposes one invoice.

The loop is written by hand (no tool runner) so that every model turn and
every tool call lands in the activity log, and so that the agent can only
ever *propose*. It has no tool that writes to QuickBooks. Writing happens
later, in post.py, and only for drafts a person approved.
"""
from __future__ import annotations

import difflib
import json
import os
from pathlib import Path
from types import SimpleNamespace

from . import checks as chk
from .qbo import QBO
from .store import Store
from .tickets import Ticket

MODEL = os.environ.get("QBO_AGENT_MODEL", "claude-opus-5-5")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TURNS = 10

SYSTEM = """You turn a technician's completed job ticket into a draft QuickBooks invoice for a home services company. A person reviews every draft before anything is written to QuickBooks, and code checks every draft you submit.

How to work:
- Find the customer with search_customers. Match on name and service address together. If no active customer clearly matches, or more than one could, do not pick one: submit with customer_id set to an empty string and say what is unclear in open_questions.
- Get the price list with list_items and bill only for work the ticket says was done. Every line needs evidence: a short quote copied exactly from the ticket.
- Use the catalog price (price_basis "catalog") unless the ticket states a different price for that work. Then use the ticket's price (price_basis "ticket") and quote the words that state it. Items priced at 0 in the catalog are always priced from the ticket.
- If the ticket states a total and your lines do not add up to it, do not change prices or quantities to make it fit. Submit the lines the ticket supports and explain the gap in open_questions.
- The invoice date is the ticket's completion date.
- submit_invoice_draft returns the same checks the reviewer will see. If a check fails because of something you can fix, fix it and submit again. If only a person can resolve it, leave it and explain in open_questions.
- When you are done, reply with one or two plain sentences for the reviewer."""

TOOLS = [
    {
        "name": "search_customers",
        "description": "Search QuickBooks customers by name and/or street address. Returns up to five closest matches, including inactive customers, which cannot be invoiced.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Name, address or both, as written on the ticket"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_items",
        "description": "List the products and services in QuickBooks with their catalog prices.",
        "strict": True,
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
    {
        "name": "submit_invoice_draft",
        "description": "Submit the draft invoice for this ticket. Nothing is written to QuickBooks. Returns the checks a reviewer will see; resubmit to replace the draft.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "QuickBooks customer Id, or empty if unclear"},
                "txn_date": {"type": "string", "description": "Invoice date, YYYY-MM-DD"},
                "lines": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "item_id": {"type": "string"},
                            "description": {"type": "string", "description": "Line text the customer will see"},
                            "qty": {"type": "number"},
                            "unit_price": {"type": "number"},
                            "price_basis": {"type": "string", "enum": ["catalog", "ticket"]},
                            "evidence": {"type": "string", "description": "Words copied exactly from the ticket that support this line"},
                        },
                        "required": ["item_id", "description", "qty", "unit_price", "price_basis", "evidence"],
                        "additionalProperties": False,
                    },
                },
                "open_questions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Anything a person must decide before this can be approved; empty if nothing",
                },
            },
            "required": ["customer_id", "txn_date", "lines", "open_questions"],
            "additionalProperties": False,
        },
    },
]


def search_customers(qbo: QBO, query: str) -> list[dict]:
    q = query.lower()
    scored = []
    for c in qbo.customers():
        addr = c.get("BillAddr", {})
        hay = f"{c['DisplayName']} {addr.get('Line1', '')} {addr.get('City', '')}".lower()
        score = difflib.SequenceMatcher(None, q, hay).ratio()
        score += 0.15 * len(set(q.replace(",", " ").split()) & set(hay.split()))
        scored.append((score, c))
    scored.sort(key=lambda s: s[0], reverse=True)
    return [
        {"id": c["Id"], "name": c["DisplayName"], "address": c.get("BillAddr", {}).get("Line1", ""),
         "city": c.get("BillAddr", {}).get("City", ""), "active": c.get("Active", True)}
        for _, c in scored[:5]
    ]


def list_items(qbo: QBO) -> list[dict]:
    return [
        {"id": i["Id"], "name": i["Name"], "description": i.get("Description", ""),
         "catalog_price": i.get("UnitPrice", 0)}
        for i in qbo.items() if i.get("Active", True)
    ]


# --- clients ---------------------------------------------------------------

def live_client():
    import anthropic

    key = os.environ.get("QBO_AGENT_ANTHROPIC_API_KEY")
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


def _ns(value):
    """Turn a recorded response back into attribute access, leaving tool inputs as dicts."""
    if isinstance(value, dict):
        return SimpleNamespace(**{k: (v if k == "input" else _ns(v)) for k, v in value.items()})
    if isinstance(value, list):
        return [_ns(v) for v in value]
    return value


class ReplayClient:
    """Plays back model responses recorded from a real run, in order, for one ticket."""

    def __init__(self, recording: Path):
        self.responses = json.loads(recording.read_text(encoding="utf-8"))
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **_):
        if not self.responses:
            raise RuntimeError("recording has no more responses")
        return _ns(self.responses.pop(0))


# --- the loop --------------------------------------------------------------

def draft_ticket(ticket: Ticket, qbo: QBO, store: Store, client, record_to: Path | None = None) -> int:
    store.log("agent", "ticket_received", ticket.job_id, detail={"completed": ticket.completed})
    messages: list = [{"role": "user", "content": f"Job ticket {ticket.job_id}:\n\n{ticket.text}"}]
    recorded: list[dict] = []
    latest: dict | None = None
    latest_checks: list[dict] = []
    summary = ""
    model_used = MODEL

    for _ in range(MAX_TURNS):
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            output_config={"effort": "medium"},
            cache_control={"type": "ephemeral"},
            system=SYSTEM,
            tools=TOOLS,
            messages=messages,
        )
        if record_to is not None and hasattr(response, "to_dict"):
            recorded.append(response.to_dict())
        model_used = getattr(response, "model", MODEL)
        usage = getattr(response, "usage", None)
        store.log("agent", "model_turn", ticket.job_id, detail={
            "stop_reason": response.stop_reason, "model": model_used,
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None)})

        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            summary = f"The model declined this ticket ({getattr(details, 'category', 'no category')})."
            break
        if response.stop_reason == "max_tokens":
            summary = "The model ran out of output room before finishing."
            break

        messages.append({"role": "assistant", "content": response.content})
        tool_uses = [b for b in response.content if b.type == "tool_use"]
        if not tool_uses:
            summary = " ".join(b.text for b in response.content if b.type == "text").strip()
            break

        results = []
        for tu in tool_uses:
            args = tu.input if isinstance(tu.input, dict) else json.loads(tu.input)
            is_error = False
            if tu.name == "search_customers":
                out = search_customers(qbo, args["query"])
            elif tu.name == "list_items":
                out = list_items(qbo)
            elif tu.name == "submit_invoice_draft":
                latest = args
                latest_checks = chk.as_dicts(chk.check_draft(args, ticket, qbo, store.open_jobs()))
                out = {"checks": latest_checks,
                       "blocking": len(chk.blocking(latest_checks)),
                       "total": str(chk.draft_total(args))}
                store.log("code", "draft_checked", ticket.job_id, detail=out)
            else:
                out, is_error = {"error": f"unknown tool {tu.name}"}, True
            store.log("agent", "tool_call", ticket.job_id, detail={"tool": tu.name, "input": args})
            results.append({"type": "tool_result", "tool_use_id": tu.id,
                            "content": json.dumps(out, default=str), "is_error": is_error})
        messages.append({"role": "user", "content": results})
    else:
        summary = summary or f"Stopped after {MAX_TURNS} turns without finishing."

    if record_to is not None and recorded:
        record_to.mkdir(parents=True, exist_ok=True)
        (record_to / f"{ticket.job_id}.json").write_text(json.dumps(recorded, indent=1, default=str), encoding="utf-8")

    draft = latest or {"customer_id": "", "txn_date": "", "lines": [], "open_questions": [summary or "no draft submitted"]}
    if latest is None:
        latest_checks = chk.as_dicts(chk.check_draft(draft, ticket, qbo, store.open_jobs()))
    status = "needs_person" if (draft.get("open_questions") or chk.blocking(latest_checks)) else "ready"
    draft_id = store.add_draft(ticket.job_id, status, draft, latest_checks, summary, model_used)
    store.log("agent", "draft_saved", ticket.job_id, draft_id,
              detail={"status": status, "total": str(chk.draft_total(draft)), "summary": summary})
    return draft_id
