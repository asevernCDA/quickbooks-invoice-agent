"""QuickBooks Online access: an offline stand-in and the real sandbox API.

Both expose the same five calls, so the agent, the checks and the posting
step never know which one they are talking to.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import shutil
from pathlib import Path
from typing import Protocol

ROOT = Path(__file__).resolve().parent
SEED = ROOT / "fake_company.json"


class QBO(Protocol):
    def customers(self) -> list[dict]: ...
    def items(self) -> list[dict]: ...
    def find_invoice_by_docnumber(self, doc_number: str) -> dict | None: ...
    def create_invoice(self, payload: dict) -> dict: ...
    def get_invoice(self, invoice_id: str) -> dict: ...


class FakeQBO:
    """An invented company kept in a JSON file, shaped like the QuickBooks API."""

    def __init__(self, path: Path):
        self.path = path
        if not path.exists():
            self.reset()

    def reset(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SEED, self.path)

    def _load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def customers(self) -> list[dict]:
        return self._load()["customers"]

    def items(self) -> list[dict]:
        return self._load()["items"]

    def find_invoice_by_docnumber(self, doc_number: str) -> dict | None:
        return next((i for i in self._load()["invoices"] if i.get("DocNumber") == doc_number), None)

    def create_invoice(self, payload: dict) -> dict:
        data = self._load()
        invoice = copy.deepcopy(payload)
        invoice["Id"] = str(max((int(i["Id"]) for i in data["invoices"]), default=100) + 1)
        invoice["TotalAmt"] = round(sum(line["Amount"] for line in invoice["Line"]), 2)
        data["invoices"].append(invoice)
        self._save(data)
        return invoice

    def get_invoice(self, invoice_id: str) -> dict:
        return next(i for i in self._load()["invoices"] if i["Id"] == invoice_id)


class SandboxQBO:
    """The QuickBooks Online sandbox through Intuit's v3 REST API.

    Needs QBO_CLIENT_ID, QBO_CLIENT_SECRET, QBO_REALM_ID and QBO_REFRESH_TOKEN
    (see README). Intuit rotates the refresh token, so the newest one is kept
    in state/qbo_tokens.json, which git ignores.
    """

    TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
    BASE_URL = "https://sandbox-quickbooks.api.intuit.com/v3/company/{realm}"
    MINOR_VERSION = "75"

    def __init__(self, token_file: Path):
        import requests  # only needed for the live sandbox

        self.requests = requests
        self.token_file = token_file
        self.realm = os.environ["QBO_REALM_ID"]
        self.base = self.BASE_URL.format(realm=self.realm)
        self.access_token: str | None = None

    def _refresh(self) -> None:
        stored = json.loads(self.token_file.read_text()) if self.token_file.exists() else {}
        refresh_token = stored.get("refresh_token") or os.environ["QBO_REFRESH_TOKEN"]
        basic = base64.b64encode(f"{os.environ['QBO_CLIENT_ID']}:{os.environ['QBO_CLIENT_SECRET']}".encode()).decode()
        resp = self.requests.post(
            self.TOKEN_URL,
            headers={"Authorization": f"Basic {basic}", "Accept": "application/json"},
            data={"grant_type": "refresh_token", "refresh_token": refresh_token},
            timeout=30,
        )
        resp.raise_for_status()
        tokens = resp.json()
        self.access_token = tokens["access_token"]
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps({"refresh_token": tokens["refresh_token"]}))

    def _request(self, method: str, path: str, **kwargs) -> dict:
        if self.access_token is None:
            self._refresh()
        for attempt in (1, 2):
            resp = self.requests.request(
                method, f"{self.base}/{path}",
                headers={"Authorization": f"Bearer {self.access_token}", "Accept": "application/json"},
                params={"minorversion": self.MINOR_VERSION, **kwargs.pop("params", {})},
                timeout=30, **kwargs,
            )
            if resp.status_code == 401 and attempt == 1:
                self._refresh()
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError("unreachable")

    def _query(self, sql: str, entity: str) -> list[dict]:
        return self._request("GET", "query", params={"query": sql})["QueryResponse"].get(entity, [])

    def customers(self) -> list[dict]:
        return self._query("select * from Customer where Active in (true, false) maxresults 1000", "Customer")

    def items(self) -> list[dict]:
        return self._query("select * from Item where Active in (true, false) maxresults 1000", "Item")

    def find_invoice_by_docnumber(self, doc_number: str) -> dict | None:
        safe = doc_number.replace("'", "\\'")
        found = self._query(f"select * from Invoice where DocNumber = '{safe}'", "Invoice")
        return found[0] if found else None

    def create_invoice(self, payload: dict) -> dict:
        return self._request("POST", "invoice", json=payload)["Invoice"]

    def get_invoice(self, invoice_id: str) -> dict:
        return self._request("GET", f"invoice/{invoice_id}")["Invoice"]


def connect(state_dir: Path) -> QBO:
    backend = os.environ.get("QBO_BACKEND", "fake")
    if backend == "sandbox":
        return SandboxQBO(state_dir / "qbo_tokens.json")
    return FakeQBO(state_dir / "fake_qbo.json")
