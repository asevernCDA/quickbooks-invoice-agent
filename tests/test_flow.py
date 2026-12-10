"""The loop, approval and posting, end to end against the invented company.

The model here is a scripted test double: it returns fixed tool calls so the
harness can be tested without the API. It says nothing about how well Claude
drafts; the recordings in recordings/ are real model runs.
"""
import json
from types import SimpleNamespace

import pytest

from qbo_agent import agent, review
from qbo_agent.qbo import FakeQBO
from qbo_agent.store import Store
from qbo_agent.tickets import parse

TICKET = parse("""Job: JOB-1001
Completed: 2026-03-02
Customer: Maria Delgado, 1418 Birchwood Dr, Ankeny

No heat call. Ran diagnostic, found cracked hot surface igniter. Replaced igniter and cycled the furnace three times, lighting normally.
""")

GOOD = {"customer_id": "1", "txn_date": "2026-03-02", "open_questions": [], "lines": [
    {"item_id": "1", "description": "Diagnostic", "qty": 1, "unit_price": 89, "price_basis": "catalog",
     "evidence": "Ran diagnostic"},
    {"item_id": "5", "description": "Igniter replacement", "qty": 1, "unit_price": 245, "price_basis": "catalog",
     "evidence": "Replaced igniter"}]}


def tool_turn(name, args, n=1):
    return SimpleNamespace(stop_reason="tool_use", model="test-double", usage=None,
                           content=[SimpleNamespace(type="tool_use", id=f"t{n}", name=name, input=args)])


def text_turn(text):
    return SimpleNamespace(stop_reason="end_turn", model="test-double", usage=None,
                           content=[SimpleNamespace(type="text", text=text)])


class Scripted:
    def __init__(self, turns):
        self.turns, self.calls = list(turns), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.turns.pop(0)


@pytest.fixture
def env(tmp_path):
    return Store(tmp_path / "agent.db"), FakeQBO(tmp_path / "qbo.json")


def test_agent_fixes_a_failed_check_then_a_person_approves_and_it_posts(env):
    store, qbo = env
    bad = json.loads(json.dumps(GOOD))
    bad["lines"][1]["unit_price"] = 240  # not the catalog price; the check sends it back
    client = Scripted([
        tool_turn("search_customers", {"query": "Maria Delgado 1418 Birchwood"}, 1),
        tool_turn("submit_invoice_draft", bad, 2),
        tool_turn("submit_invoice_draft", GOOD, 3),
        text_turn("Diagnostic and igniter for Maria Delgado, 334.00."),
    ])
    draft_id = agent.draft_ticket(TICKET, qbo, store, client)
    row = store.get(draft_id)
    assert row["status"] == "ready"
    # the failed first attempt was reported back to the model
    first_result = json.loads(client.calls[2]["messages"][-1]["content"][0]["content"])
    assert first_result["blocking"] == 1
    # the agent cannot write: no tool it was given touches QuickBooks
    assert {t["name"] for t in client.calls[0]["tools"]} == {"search_customers", "list_items", "submit_invoice_draft"}
    assert qbo.find_invoice_by_docnumber("JOB-1001") is None

    review.approve(store, draft_id, by="reviewer")
    assert review.post_approved(store, qbo, {"JOB-1001": TICKET}) == {"JOB-1001": "posted"}
    invoice = qbo.find_invoice_by_docnumber("JOB-1001")
    assert invoice["TotalAmt"] == 334.0
    events = [e["event"] for e in store.events("JOB-1001")]
    for expected in ("ticket_received", "draft_checked", "draft_saved", "approved", "invoice_created", "readback_checked"):
        assert expected in events


def test_open_questions_cannot_be_approved(env):
    store, qbo = env
    unsure = {**GOOD, "customer_id": "", "open_questions": ["Two customers could match."]}
    draft_id = agent.draft_ticket(TICKET, qbo, store, Scripted([tool_turn("submit_invoice_draft", unsure), text_turn("Unsure.")]))
    assert store.get(draft_id)["status"] == "needs_person"
    with pytest.raises(SystemExit):
        review.approve(store, draft_id, by="reviewer")


def test_refusal_is_recorded_not_retried(env):
    store, qbo = env
    refusal = SimpleNamespace(stop_reason="refusal", model="test-double", usage=None, content=[],
                              stop_details=SimpleNamespace(category=None))
    draft_id = agent.draft_ticket(TICKET, qbo, store, Scripted([refusal]))
    row = store.get(draft_id)
    assert row["status"] == "needs_person" and "declined" in row["summary"]


def test_posting_rechecks_and_blocks_a_job_invoiced_since_approval(env):
    store, qbo = env
    draft_id = agent.draft_ticket(TICKET, qbo, store, Scripted([tool_turn("submit_invoice_draft", GOOD), text_turn("ok")]))
    review.approve(store, draft_id, by="reviewer")
    qbo.create_invoice({"CustomerRef": {"value": "1"}, "TxnDate": "2026-03-02", "DocNumber": "JOB-1001",
                        "Line": [{"DetailType": "SalesItemLineDetail", "Amount": 334.0,
                                  "SalesItemLineDetail": {"ItemRef": {"value": "1"}, "Qty": 1, "UnitPrice": 334.0}}]})
    assert review.post_approved(store, qbo, {"JOB-1001": TICKET}) == {"JOB-1001": "post_blocked"}


def test_readback_mismatch_is_flagged(env):
    store, qbo = env

    class DropsALine(FakeQBO):
        def create_invoice(self, payload):
            return super().create_invoice({**payload, "Line": payload["Line"][:1]})

    lossy = DropsALine(qbo.path)
    draft_id = agent.draft_ticket(TICKET, lossy, store, Scripted([tool_turn("submit_invoice_draft", GOOD), text_turn("ok")]))
    review.approve(store, draft_id, by="reviewer")
    assert review.post_approved(store, lossy, {"JOB-1001": TICKET}) == {"JOB-1001": "readback_mismatch"}
