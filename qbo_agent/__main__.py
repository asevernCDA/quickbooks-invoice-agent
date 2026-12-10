"""Command line: python -m qbo_agent <command>

  draft [JOB ...] [--live]     draft invoices for tickets not yet drafted
                               (default: replay the recorded model runs, offline and free;
                                --live calls Claude and records the run)
  list                         every draft and its status
  show ID                      one draft, its lines and every check
  approve ID --by NAME [--large-ok]
  reject ID --by NAME --reason TEXT
  post                         write approved drafts to QuickBooks and read each back
  log [--job JOB]              the activity log
  reset                        clear drafts and the log, and restore the invented company
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state"
TICKETS = ROOT / "tickets"
RECORDINGS = ROOT / "recordings"


def load_env(path: Path) -> None:
    """Read .env into this process only, so keys never need to be exported in a shell."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


def main() -> None:
    load_env(ROOT / ".env")
    from . import agent, review
    from .qbo import FakeQBO, connect
    from .store import Store
    from .tickets import load_all

    parser = argparse.ArgumentParser(prog="python -m qbo_agent", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("draft"); p.add_argument("jobs", nargs="*"); p.add_argument("--live", action="store_true")
    sub.add_parser("list")
    p = sub.add_parser("show"); p.add_argument("id", type=int)
    p = sub.add_parser("approve"); p.add_argument("id", type=int); p.add_argument("--by", required=True)
    p.add_argument("--large-ok", action="store_true")
    p = sub.add_parser("reject"); p.add_argument("id", type=int); p.add_argument("--by", required=True)
    p.add_argument("--reason", required=True)
    sub.add_parser("post")
    p = sub.add_parser("log"); p.add_argument("--job")
    sub.add_parser("reset")
    args = parser.parse_args()

    if args.cmd == "reset":
        (STATE / "agent.db").unlink(missing_ok=True)
        if os.environ.get("QBO_BACKEND", "fake") == "fake":
            FakeQBO(STATE / "fake_qbo.json").reset()
        print("reset: drafts and log cleared, invented company restored")
        return

    store = Store(STATE / "agent.db")
    qbo = connect(STATE)
    tickets = {t.job_id: t for t in load_all(TICKETS)}

    if args.cmd == "draft":
        wanted = args.jobs or [j for j in tickets if j not in store.drafted_jobs()]
        for job_id in wanted:
            if args.live:
                client, record_to = agent.live_client(), RECORDINGS
            else:
                recording = RECORDINGS / f"{job_id}.json"
                if not recording.exists():
                    print(f"{job_id}: no recording; run with --live to call Claude")
                    continue
                client, record_to = agent.ReplayClient(recording), None
            draft_id = agent.draft_ticket(tickets[job_id], qbo, store, client, record_to)
            row = store.get(draft_id)
            print(f"{job_id}: draft {draft_id} {row['status']}  {row['summary']}")

    elif args.cmd == "list":
        from .checks import draft_total
        for row in store.drafts():
            total = draft_total(json.loads(row["draft"]))
            print(f"{row['id']:>3}  {row['job_id']}  {row['status']:<17} {total:>10}  "
                  f"{row['qbo_invoice_id'] or ''}")

    elif args.cmd == "show":
        from .checks import draft_total, line_amount
        row = store.get(args.id)
        draft = json.loads(row["draft"])
        print(f"Draft {row['id']} for {row['job_id']}: {row['status']}  (model {row['model']})")
        print(f"Customer {draft.get('customer_id') or '(none)'}, date {draft.get('txn_date')}")
        for line in draft.get("lines", []):
            print(f"  item {line['item_id']:>3}  {line['qty']} x {line['unit_price']} = {line_amount(line)}  "
                  f"[{line['price_basis']}] {line['description']}\n           evidence: \"{line['evidence']}\"")
        print(f"Total {draft_total(draft)}")
        for q in draft.get("open_questions", []):
            print(f"  QUESTION: {q}")
        for c in json.loads(row["checks"]):
            print(f"  {c['status'].upper():<5} {c['code']}: {c['detail']}")
        if row["summary"]:
            print(f"Agent: {row['summary']}")

    elif args.cmd == "approve":
        print(review.approve(store, args.id, args.by, args.large_ok))
    elif args.cmd == "reject":
        print(review.reject(store, args.id, args.by, args.reason))
    elif args.cmd == "post":
        for job_id, outcome in review.post_approved(store, qbo, tickets).items():
            print(f"{job_id}: {outcome}")
    elif args.cmd == "log":
        for e in store.events(args.job):
            print(f"{e['at']}  {e['job_id'] or '':<9} {e['actor']:<6} {e['event']:<16} {e['detail']}")


if __name__ == "__main__":
    main()
