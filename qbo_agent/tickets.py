"""Read a technician's job ticket. Code reads the header facts; the agent reads the notes."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


@dataclass
class Ticket:
    job_id: str
    completed: str
    text: str
    stated_total: Decimal | None


def _header(text: str, name: str) -> str:
    match = re.search(rf"^{name}:\s*(.+)$", text, re.MULTILINE)
    if not match:
        raise ValueError(f"ticket has no {name}: line")
    return match.group(1).strip()


def parse(text: str) -> Ticket:
    total = re.search(r"ticket total:?\s*\$([\d,]+\.\d{2})", text, re.IGNORECASE)
    return Ticket(
        job_id=_header(text, "Job"),
        completed=_header(text, "Completed"),
        text=text.strip(),
        stated_total=Decimal(total.group(1).replace(",", "")) if total else None,
    )


def load_all(folder: Path) -> list[Ticket]:
    return [parse(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.txt"))]
