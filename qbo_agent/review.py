"""The person's side: approve or reject, then post what was approved."""
from __future__ import annotations

import json

from . import checks as chk
from .qbo import QBO
from .store import Store, now
from .tickets import Ticket


def approve(store: Store, draft_id: int, by: str, large_ok: bool = False) -> str:
    row = store.get(draft_id)
    if row["status"] != "ready":
        raise SystemExit(f"draft {draft_id} is {row['status']}; only ready drafts can be approved")
    held = chk.holds(json.loads(row["checks"]))
    if held and not large_ok:
        raise SystemExit(f"draft {draft_id} is held: {held[0]['detail']}")
    store.update(draft_id, status="approved", approved_by=by, approved_at=now(), large_ok=int(large_ok))
    store.log("person", "approved", row["job_id"], draft_id, detail={"by": by, "large_ok": large_ok})
    return "approved"


def reject(store: Store, draft_id: int, by: str, reason: str) -> str:
    row = store.get(draft_id)
    if row["status"] in ("posted", "rejected"):
        raise SystemExit(f"draft {draft_id} is already {row['status']}")
    store.update(draft_id, status="rejected", decision_note=f"{by}: {reason}")
    store.log("person", "rejected", row["job_id"], draft_id, detail={"by": by, "reason": reason})
    return "rejected"


def post_approved(store: Store, qbo: QBO, tickets: dict[str, Ticket]) -> dict[str, str]:
    """Write every approved draft to QuickBooks, then read each one back and compare."""
    outcomes = {}
    for row in store.drafts("approved"):
        draft_id, job_id = row["id"], row["job_id"]
        draft = json.loads(row["draft"])
        recheck = chk.as_dicts(chk.check_draft(draft, tickets[job_id], qbo, store.open_jobs(exclude_draft=draft_id)))
        if chk.blocking(recheck):
            store.update(draft_id, status="post_blocked", checks=json.dumps(recheck))
            store.log("code", "post_blocked", job_id, draft_id, detail={"failed": chk.blocking(recheck)})
            outcomes[job_id] = "post_blocked"
            continue
        note = f"Drafted by agent, approved by {row['approved_by']} at {row['approved_at']} (draft {draft_id})"
        payload = chk.invoice_payload(draft, job_id, note)
        created = qbo.create_invoice(payload)
        store.log("qbo", "invoice_created", job_id, draft_id, detail={"invoice_id": created["Id"]})
        stored = qbo.get_invoice(created["Id"])
        diffs = chk.compare_readback(payload, stored)
        status = "readback_mismatch" if diffs else "posted"
        store.update(draft_id, status=status, qbo_invoice_id=created["Id"], posted_at=now())
        store.log("code", "readback_checked", job_id, draft_id,
                  detail={"invoice_id": created["Id"], "matches": not diffs, "differences": diffs})
        outcomes[job_id] = status
    return outcomes
