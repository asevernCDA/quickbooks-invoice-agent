# quickbooks-invoice-agent

![tests](https://github.com/asevernCDA/quickbooks-invoice-agent/actions/workflows/ci.yml/badge.svg)

Your technicians finish a job and write it up in their own words. Someone in the office then reads every ticket, finds the customer in QuickBooks, picks the right items and types the invoice. It is slow, and the mistakes (the wrong customer, a price that does not match the price list, a job billed twice) show up later as disputes.

This repository is a Claude agent that drafts those invoices, built so that it cannot do damage:

- **It can only propose.** The agent's tools search customers, list items and submit a draft. None of them writes to QuickBooks.
- **Code checks every draft,** the same checks the reviewer sees: the customer exists and is active, every line quotes the ticket word for word, prices match the price list unless the ticket states a different price, lines add up to any total the ticket states, the date is the completion date, and the job has not been invoiced already. When a check fails, the agent sees why and can fix it. When only a person can resolve it, the agent says so instead of guessing.
- **A person approves every invoice.** Drafts with open questions or failed checks cannot be approved. Invoices over $5,000 need an extra flag.
- **Posting checks twice.** Right before writing, the checks run again in case QuickBooks changed since approval. After writing, the invoice is read back and every field compared with what was sent.
- **Everything is logged:** each model turn, each tool call, each check, who approved what and when, and what QuickBooks returned.

**All data is invented:** a fictional home services company with ten customers, twelve items and eight job tickets.

## The eight tickets

Each ticket tests something an office manager would catch:

| Ticket | What it tests |
|---|---|
| JOB-1001 | A clean repair: diagnostic plus a flat rate part |
| JOB-1002 | The ticket says "Jon Alvarez"; QuickBooks has an active Jonathan Alvarez at that address and an inactive Jon Alvarez elsewhere |
| JOB-1003 | A service plan price written on the ticket overrides the catalog price |
| JOB-1004 | Three items, a quantity, and a stated total that should match |
| JOB-1005 | "Smith, Maple St": two customers named Smith live on Maple St |
| JOB-1006 | The office already invoiced this job |
| JOB-1007 | A $9,800 install priced from a signed quote, over the large invoice limit |
| JOB-1008 | The stated total does not match the work at catalog prices |

## Run it

Python 3.12.

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pytest

python -m qbo_agent reset
python -m qbo_agent draft            # replays the recorded model turns: offline, no API key
python -m qbo_agent list
python -m qbo_agent show 1
python -m qbo_agent approve 1 --by "Your Name"
python -m qbo_agent post             # writes to the invented company and reads each invoice back
python -m qbo_agent log --job JOB-1001
```

`draft --live` calls Claude instead of replaying, and records the run to `recordings/`. Put a Claude API key in `.env` as `QBO_AGENT_ANTHROPIC_API_KEY` (copy `.env.example`), or leave it blank to use the default Anthropic credentials. The default model is `claude-opus-5-5`; set `QBO_AGENT_MODEL` to change it.

## How it is built

```
qbo_agent/
  agent.py      the Claude loop: three tools, none of which writes
  checks.py     every check, the invoice payload, and the read back comparison
  review.py     approve, reject, and post with a recheck and a read back
  store.py      drafts and the activity log in SQLite
  qbo.py        QuickBooks: an offline stand-in and the Intuit v3 API
  tickets.py    reads ticket headers (job, completion date, stated total)
tickets/        the eight invented job tickets
recordings/     the model's turns for each ticket, replayed by default (see below)
tests/          checks on hand written drafts; the loop, approval and posting end to end
```

The agent loop is written by hand rather than with a tool runner, so every turn can be logged and the agent never holds a write tool. Amounts are computed in code from quantity and price; the model never supplies a line amount or a total. Requests use Claude's server side refusal fallback, and a refusal is recorded as a draft that needs a person rather than retried.

The tests use a scripted stand in for the model, so they test the harness (tool dispatch, the check feedback loop, approval rules, posting, the read back), not the model's judgment.

## Where the recordings come from

The recordings in `recordings/` were made by Claude Opus 5.5 working inside a Claude Code session: it called the same three tools through this harness, with the same system prompt, and its turns were saved in the API's response format. They are not API runs, so they carry no token counts, and each turn is marked with its source. The same session also wrote the tickets and the invented company, so the recordings show the whole path working end to end; they are not an independent test of how well the model drafts. For that, run `draft --live` on tickets you did not write yourself; it records real API responses in the same place.

## Connecting a real QuickBooks sandbox

`qbo.py` includes a client for Intuit's QuickBooks Online v3 API with OAuth token refresh. Set `QBO_BACKEND=sandbox` and the four `QBO_` values in `.env` from an Intuit developer app and its sandbox company. The sandbox company comes with Intuit's own sample customers and items, so the invented customers and items here have to be created in it before the tickets will match.

## License

MIT
