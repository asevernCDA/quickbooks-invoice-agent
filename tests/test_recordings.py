"""Replays every recording in recordings/ through the real harness and checks where each ticket lands."""
from pathlib import Path

import pytest

from qbo_agent import agent
from qbo_agent.qbo import FakeQBO
from qbo_agent.store import Store
from qbo_agent.tickets import load_all

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {
    "JOB-1001": ("ready", "334.00"),
    "JOB-1002": ("ready", "129.00"),
    "JOB-1003": ("ready", "99.00"),
    "JOB-1004": ("ready", "394.00"),
    "JOB-1005": ("needs_person", "89.00"),   # two Smiths on Maple St
    "JOB-1006": ("needs_person", "249.00"),  # already invoiced
    "JOB-1007": ("ready", "9800.00"),        # ready, but held for --large-ok
    "JOB-1008": ("needs_person", "335.00"),  # stated total does not match
}


@pytest.mark.parametrize("job_id", sorted(EXPECTED))
def test_recording_lands_where_expected(tmp_path, job_id):
    import json
    from qbo_agent.checks import draft_total, holds

    store, qbo = Store(tmp_path / "agent.db"), FakeQBO(tmp_path / "qbo.json")
    ticket = {t.job_id: t for t in load_all(ROOT / "tickets")}[job_id]
    row = store.get(agent.draft_ticket(ticket, qbo, store, agent.ReplayClient(ROOT / "recordings" / f"{job_id}.json")))
    status, total = EXPECTED[job_id]
    assert (row["status"], str(draft_total(json.loads(row["draft"])))) == (status, total)
    assert bool(holds(json.loads(row["checks"]))) == (job_id == "JOB-1007")
