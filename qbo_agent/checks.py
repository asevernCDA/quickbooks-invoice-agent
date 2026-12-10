"""Checks every draft must pass, run in code, never by the model.

The agent sees these results when it submits a draft and can fix what it can.
The reviewer sees the same results. They run again right before posting,
because QuickBooks can change between approval and posting.

Statuses: pass, fail (blocks approval), hold (needs an explicit extra approval).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from .qbo import QBO
from .tickets import Ticket

LARGE_INVOICE = Decimal("5000.00")
CENT = Decimal("0.01")


@dataclass
class Check:
    code: str
    status: str  # pass | fail | hold
    detail: str


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def line_amount(line: dict) -> Decimal:
    return money(Decimal(str(line["qty"])) * Decimal(str(line["unit_price"])))


def draft_total(draft: dict) -> Decimal:
    return sum((line_amount(line) for line in draft.get("lines", [])), Decimal("0.00"))


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _dollar_figures(text: str) -> set[Decimal]:
    return {money(m.replace(",", "")) for m in re.findall(r"\$([\d,]+(?:\.\d{2})?)", text)}


def check_draft(draft: dict, ticket: Ticket, qbo: QBO, other_open_jobs: set[str],
                today: date | None = None) -> list[Check]:
    today = today or date.today()
    checks: list[Check] = []
    customers = {c["Id"]: c for c in qbo.customers()}
    items = {i["Id"]: i for i in qbo.items()}
    ticket_text = _normalize(ticket.text)

    customer_id = draft.get("customer_id") or ""
    customer = customers.get(customer_id)
    if not customer_id:
        checks.append(Check("customer", "fail", "no customer chosen"))
    elif customer is None:
        checks.append(Check("customer", "fail", f"customer {customer_id} does not exist in QuickBooks"))
    elif not customer.get("Active", True):
        checks.append(Check("customer", "fail", f"{customer['DisplayName']} ({customer_id}) is an inactive customer"))
    else:
        checks.append(Check("customer", "pass", f"{customer['DisplayName']} ({customer_id})"))

    if draft.get("txn_date") != ticket.completed:
        checks.append(Check("invoice_date", "fail",
                            f"invoice date {draft.get('txn_date')} is not the completion date {ticket.completed}"))
    elif date.fromisoformat(ticket.completed) > today:
        checks.append(Check("invoice_date", "fail", f"completion date {ticket.completed} is in the future"))
    else:
        checks.append(Check("invoice_date", "pass", ticket.completed))

    lines = draft.get("lines", [])
    if not lines:
        checks.append(Check("lines", "fail", "the draft has no lines"))
    for n, line in enumerate(lines, start=1):
        label = f"line {n}"
        item = items.get(line.get("item_id", ""))
        if item is None or not item.get("Active", True):
            checks.append(Check("line_item", "fail", f"{label}: item {line.get('item_id')} is not an active item"))
            continue
        problems = []
        if Decimal(str(line["qty"])) <= 0:
            problems.append("quantity must be more than zero")
        if Decimal(str(line["unit_price"])) < 0:
            problems.append("price cannot be negative")
        evidence = _normalize(line.get("evidence", ""))
        if not evidence or evidence not in ticket_text:
            problems.append("evidence is not quoted from the ticket")
        catalog = money(item.get("UnitPrice", 0))
        price = money(line["unit_price"])
        if line.get("price_basis") == "catalog":
            if catalog == 0:
                problems.append(f"{item['Name']} has no catalog price, so the price must come from the ticket")
            elif price != catalog:
                problems.append(f"price {price} is not the catalog price {catalog}")
        elif line.get("price_basis") == "ticket":
            if price not in _dollar_figures(line.get("evidence", "")):
                problems.append(f"price {price} does not appear in the quoted evidence")
        else:
            problems.append("price_basis must be catalog or ticket")
        if problems:
            checks.append(Check("line_item", "fail", f"{label} ({item['Name']}): " + "; ".join(problems)))
        else:
            checks.append(Check("line_item", "pass",
                                f"{label} ({item['Name']}): {line['qty']} x {price} = {line_amount(line)}"))

    total = draft_total(draft)
    if ticket.stated_total is not None:
        if total != ticket.stated_total:
            checks.append(Check("ticket_total", "fail",
                                f"lines add up to {total}; the ticket states {ticket.stated_total}"))
        else:
            checks.append(Check("ticket_total", "pass", f"lines add up to the stated {total}"))

    existing = qbo.find_invoice_by_docnumber(ticket.job_id)
    if existing is not None:
        checks.append(Check("not_already_invoiced", "fail",
                            f"QuickBooks already has invoice {existing['Id']} for {ticket.job_id}"))
    elif ticket.job_id in other_open_jobs:
        checks.append(Check("not_already_invoiced", "fail", f"another open draft exists for {ticket.job_id}"))
    else:
        checks.append(Check("not_already_invoiced", "pass", f"no invoice for {ticket.job_id} yet"))

    if total > LARGE_INVOICE:
        checks.append(Check("large_invoice", "hold",
                            f"total {total} is over {LARGE_INVOICE}; approval needs --large-ok"))
    return checks


def as_dicts(checks: list[Check]) -> list[dict]:
    return [asdict(c) for c in checks]


def blocking(checks: list[dict]) -> list[dict]:
    return [c for c in checks if c["status"] == "fail"]


def holds(checks: list[dict]) -> list[dict]:
    return [c for c in checks if c["status"] == "hold"]


def invoice_payload(draft: dict, job_id: str, note: str) -> dict:
    """The exact invoice that will be written, with amounts computed here, not by the model."""
    return {
        "CustomerRef": {"value": draft["customer_id"]},
        "TxnDate": draft["txn_date"],
        "DocNumber": job_id,
        "PrivateNote": note,
        "Line": [
            {
                "DetailType": "SalesItemLineDetail",
                "Amount": float(line_amount(line)),
                "Description": line["description"],
                "SalesItemLineDetail": {
                    "ItemRef": {"value": line["item_id"]},
                    "Qty": float(line["qty"]),
                    "UnitPrice": float(money(line["unit_price"])),
                },
            }
            for line in draft["lines"]
        ],
    }


def compare_readback(sent: dict, stored: dict) -> list[str]:
    """Every field written must read back exactly as sent."""
    diffs = []
    for field in ("TxnDate", "DocNumber"):
        if sent[field] != stored.get(field):
            diffs.append(f"{field}: sent {sent[field]!r}, QuickBooks has {stored.get(field)!r}")
    if sent["CustomerRef"]["value"] != stored.get("CustomerRef", {}).get("value"):
        diffs.append("customer differs")
    stored_lines = [ln for ln in stored.get("Line", []) if ln.get("DetailType") == "SalesItemLineDetail"]
    if len(stored_lines) != len(sent["Line"]):
        diffs.append(f"sent {len(sent['Line'])} lines, QuickBooks has {len(stored_lines)}")
    for n, (a, b) in enumerate(zip(sent["Line"], stored_lines), start=1):
        sa, sb = a["SalesItemLineDetail"], b.get("SalesItemLineDetail", {})
        if sa["ItemRef"]["value"] != sb.get("ItemRef", {}).get("value"):
            diffs.append(f"line {n}: item differs")
        for key in ("Qty", "UnitPrice"):
            if money(sa[key]) != money(sb.get(key, 0)):
                diffs.append(f"line {n}: {key} sent {sa[key]}, QuickBooks has {sb.get(key)}")
        if money(a["Amount"]) != money(b.get("Amount", 0)):
            diffs.append(f"line {n}: amount sent {a['Amount']}, QuickBooks has {b.get('Amount')}")
    sent_total = sum((money(line["Amount"]) for line in sent["Line"]), Decimal("0.00"))
    if sent_total != money(stored.get("TotalAmt", 0)):
        diffs.append(f"total sent {sent_total}, QuickBooks has {stored.get('TotalAmt')}")
    return diffs
