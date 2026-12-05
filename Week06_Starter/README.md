# Week 6 Starter: SmartDesk Data Desk

| Path | What it is |
| --- | --- |
| `data/` | Made-up CSV files: 60 customers, 180 invoices, 300 tickets |
| `seed_db.py` | Builds `smartdesk.db` from the CSV files. Run it again to start fresh. |
| `mcp_server/server.py` | Your MCP server (empty) |
| `app/agents_app.py`, `app/guardrails.py` | Your agent team and guardrail rules (empty) |
| `tests/` | Your tests (empty) |

## Setup (VS Code terminal, inside this folder)

| Step | Mac | Windows |
| --- | --- | --- |
| Create the environment | `python3 -m venv .venv` | `python -m venv .venv` |
| Activate it | `source .venv/bin/activate` | `.venv\Scripts\activate` |
| Install | `pip install -r requirements.txt` | `pip install -r requirements.txt` |
| Build the database | `python seed_db.py` | `python seed_db.py` |

Copy `.env.example` to `.env` and put your API key in it. Never commit `.env`.
