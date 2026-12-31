# ResolveOps — AI Support Operations Agent

An AI support operations agent for a fictional SaaS subscription company.
Core architecture principle: **the model proposes and code decides.**

## Folder Structure

```
ResolveOps/
├── app/
│   ├── api/          # FastAPI routes and authentication
│   ├── agent/        # LangGraph graph, state, nodes, prompts
│   ├── policy/       # Deterministic policy gate rules
│   ├── retrieval/    # Policy ingestion, hybrid search, reranking
│   ├── tools/        # MCP server and client
│   ├── db/           # Models, migrations, seed scripts
│   ├── config.py     # Environment-based settings (pydantic-settings)
│   └── main.py       # FastAPI application entrypoint
├── data/policies/    # Markdown policy documents (Phase 1)
├── docker/           # Postgres init SQL (pgvector extension)
├── evals/            # Test tickets, runner, reports (Phase 1 & 5)
├── tests/            # Unit and integration tests
├── ui/               # Streamlit UI (Phase 6)
├── docker-compose.yml
├── .env.example
└── pyproject.toml
```

## Quick Start (Phase 0)

From a fresh clone, copy the environment template and start the full stack (Postgres + `pgvector` and the FastAPI server):

```powershell
Copy-Item .env.example .env
docker compose up -d --build
```

*(On macOS/Linux, use `cp .env.example .env`.)*

Check service status and hit `/health`:

```powershell
docker compose ps
curl http://127.0.0.1:8000/health
```

Inside Docker Compose, the `api` container waits for `db` to pass its health check and connects over the Compose network using host `db` (not `localhost`).

### Local Development (without Docker for the API)

Requires Python **3.12+**.

1. Create and activate the virtual environment, then install pinned dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt -r requirements-dev.txt
   ```

2. Run only the database in Docker (your `.env` `DATABASE_URL` uses `localhost`):
   ```powershell
   docker compose up -d db
   ```

3. Start the API locally:
   ```powershell
   uvicorn app.main:app --reload
   ```

## Checks (CI)

```powershell
ruff check .
ruff format --check .
pytest
```
