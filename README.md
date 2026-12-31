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

1. Copy environment template:
   ```powershell
   Copy-Item .env.example .env
   ```

2. Create and activate the virtual environment, then install pinned dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt -r requirements-dev.txt
   ```

3. Start Postgres with `pgvector`:
   ```powershell
   docker compose up -d
   ```

4. Start the API:
   ```powershell
   uvicorn app.main:app --reload
   ```

5. Check health:
   ```powershell
   curl http://127.0.0.1:8000/health
   ```

## Checks (CI)

```powershell
ruff check .
ruff format --check .
pytest
```
