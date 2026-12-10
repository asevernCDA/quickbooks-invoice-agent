"""The checks, on hand written drafts against the invented company. No model involved."""
from datetime import date

import pytest

from qbo_agent import checks as chk
from qbo_agent.qbo import FakeQBO
from qbo_agent.tickets import parse

TODAY = date(2026, 3, 10)
TICKET = parse("""Job: JOB-2001
Completed: 2026-03-04
Customer: Tom Reyes, 650 Willow Ave, Grimes

Replaced contactor. Spent an extra hour on wiring. Quoted $150 for the extra hour.
Ticket total: $335.00
""")


@pytest.fixture
def qbo(tmp_path):
    return FakeQBO(tmp_path / "qbo.json")


def draft(**overrides):
    base = {
        "customer_id": "10", "txn_date": "2026-03-04", "open_questions": [],
        "lines": [
            {"item_id": "4", "description": "Contactor replacement", "qty": 1, "unit_price": 210,
             "price_basis": "catalog", "evidence": "Replaced contactor."},
            {"item_id": "2", "description": "Extra labor", "qty": 1, "unit_price": 125,
             "price_basis": "catalog", "evidence": "Spent an extra hour on wiring."},
        ],
    }
    return {**base, **overrides}


def statuses(d, qbo, open_jobs=frozenset()):
    return {(c.code, c.status) for c in chk.check_draft(d, TICKET, qbo, set(open_jobs), TODAY)}


def test_good_draft_passes(qbo):
    results = chk.check_draft(draft(), TICKET, qbo, set(), TODAY)
    assert all(c.status == "pass" for c in results), results
    assert chk.draft_total(draft()) == chk.money("335")


def test_customer_rules(qbo):
    assert ("customer", "fail") in statuses(draft(customer_id=""), qbo)
    assert ("customer", "fail") in statuses(draft(customer_id="999"), qbo)
    assert ("customer", "fail") in statuses(draft(customer_id="3"), qbo)  # inactive


def test_evidence_must_be_quoted_from_the_ticket(qbo):
    d = draft()
    d["lines"][0]["evidence"] = "Replaced the compressor."
    assert ("line_item", "fail") in statuses(d, qbo)


def test_catalog_price_must_match(qbo):
    d = draft()
    d["lines"][0]["unit_price"] = 199
    assert ("line_item", "fail") in statuses(d, qbo)


def test_ticket_price_must_appear_in_evidence(qbo):
    d = draft()
    d["lines"][1].update(unit_price=150, price_basis="ticket", evidence="Quoted $150 for the extra hour.")
    assert ("line_item", "pass") in statuses(d, qbo)
    d["lines"][1]["unit_price"] = 175
    assert ("line_item", "fail") in statuses(d, qbo)


def test_zero_priced_items_need_a_ticket_price(qbo):
    d = draft()
    d["lines"][0].update(item_id="12", unit_price=0, price_basis="catalog")
    assert ("line_item", "fail") in statuses(d, qbo)


def test_stated_total_and_date(qbo):
    d = draft()
    d["lines"] = d["lines"][:1]
    assert ("ticket_total", "fail") in statuses(d, qbo)
    assert ("invoice_date", "fail") in statuses(draft(txn_date="2026-03-05"), qbo)


def test_duplicates_blocked(qbo):
    assert ("not_already_invoiced", "fail") in statuses(draft(), qbo, {"JOB-2001"})
    ticket = parse(TICKET.text.replace("JOB-2001", "JOB-1006"))
    found = {(c.code, c.status) for c in chk.check_draft(draft(), ticket, qbo, set(), TODAY)}
    assert ("not_already_invoiced", "fail") in found


def test_large_invoice_is_held(qbo):
    ticket = parse("Job: JOB-2002\nCompleted: 2026-03-04\n\nInstalled heat pump, quoted price $9,800.00 installed.")
    d = draft(lines=[{"item_id": "11", "description": "Heat pump install", "qty": 1, "unit_price": 9800,
                      "price_basis": "ticket", "evidence": "quoted price $9,800.00 installed"}])
    found = {(c.code, c.status) for c in chk.check_draft(d, ticket, qbo, set(), TODAY)}
    assert ("large_invoice", "hold") in found
    assert not any(s == "fail" for _, s in found)


def test_readback_catches_differences(qbo):
    payload = chk.invoice_payload(draft(), "JOB-2001", "note")
    stored = qbo.create_invoice(payload)
    assert chk.compare_readback(payload, stored) == []
    stored["Line"] = stored["Line"][:1]
    stored["TotalAmt"] = 210.0
    diffs = chk.compare_readback(payload, stored)
    assert any("lines" in d for d in diffs) and any("total" in d for d in diffs)
