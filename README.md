# Repo-Ranger

Point Repo-Ranger at a GitHub repository or local folder and it indexes the codebase into PostgreSQL, scores technical debt using Python AST analysis, and runs a LangGraph multi-agent loop to refactor and verify messy files with a live code diff.

---

## Demo

[![Watch the Demo](https://img.youtube.com/vi/PASTE_YOUR_YOUTUBE_LINK_HERE/0.jpg)](https://youtu.be/VLJZkNAol-A)

*(Click to watch the walkthrough)*

---

## What It Does

Most coding assistants forget everything as soon as you restart the server or lose context on larger repos. Repo-Ranger keeps the entire workspace state in PostgreSQL and splits analysis, refactoring, and review into separate steps:

1. **Ingest & AST Scoring** — Clones a public GitHub repo (shallow clone, cleaned up right after) or reads a local directory. Computes cyclomatic branch complexity, docstring coverage, bare `except:` blocks, and a `0–100` debt score per file before calling any LLM.
2. **PostgreSQL Context & Search** — Stores repository snapshots, file metrics, and overlapping code chunks in PostgreSQL with a `tsvector` GIN full-text search index, plus execution traces and chat history.
3. **LangGraph Multi-Agent Loop** — Runs three focused steps:
   - **Analyst:** Reads static metrics + code context and picks the highest-priority file to clean up along with a structured list of issues.
   - **Developer:** Refactors that file and writes the output safely to disk + DB.
   - **Reviewer:** Runs deterministic syntax verification (`ast.parse` / JSON check) and reviews the changes. If syntax or quality fails, it loops back to the Developer with feedback to fix it automatically.
4. **Live Diff & Context Chat** — Streams progress to the UI over Server-Sent Events (SSE), renders a color-coded unified diff, and lets you chat about the codebase using retrieved PostgreSQL chunks.

---

## Architecture

```mermaid
flowchart LR
    UI["Web UI (SSE + Diff Viewer)"] --> API["FastAPI Backend"]
    API --> Ingest["Git Cloner & AST Analyzer"]
    Ingest --> DB[("PostgreSQL (Context, GIN FTS, Traces)")]
    API --> Graph["LangGraph Workflow"]
    Graph --> Analyst["Analyst Agent"]
    Analyst --> Dev["Developer Agent"]
    Dev --> Rev["Reviewer Agent (AST + LLM)"]
    Rev -- "Fix needed" --> Dev
    Rev -- "Approved" --> Diff["Unified Diff & Artifact"]
    Diff --> DB
    API --> Chat["Context Chat (DB FTS)"]
    Chat --> DB
```

---

## Tech Stack

- **Backend:** FastAPI, Uvicorn, Pydantic v2, Server-Sent Events (SSE)
- **Agents & LLMs:** LangGraph, OpenRouter (`nvidia/nemotron-3-ultra-550b-a55b:free` with fallback model support) and Google Gemini (`google-genai`)
- **Database:** PostgreSQL 16, SQLAlchemy 2.0, Alembic migrations, `JSONB` & GIN full-text search
- **Code Analysis:** Python `ast` static analyzer, `difflib` unified diff generator
- **Frontend:** Vanilla JS, Tailwind CSS, Marked.js
- **Tests & Ops:** Pytest, Docker, Docker Compose

---

## Getting Started

### Option 1: Docker Compose (App + PostgreSQL)

1. Copy `.env.example` to `.env` and add your OpenRouter or Gemini API key:
   ```bash
   cp .env.example .env
   ```
2. Start PostgreSQL and Repo-Ranger (Alembic migrations run on container startup):
   ```bash
   docker compose up --build
   ```
3. Open `http://localhost:8000`.

### Option 2: Run Locally

Make sure you have Python 3.11+ and a running PostgreSQL database, then:

```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your API_KEY, LLM_MODEL, and DATABASE_URL
alembic upgrade head
python main.py
```

### Run Tests

```bash
pytest
```

---

## Project Layout

```text
Reporanger/
├── main.py                  # Uvicorn entrypoint
├── alembic/                 # Database migrations + GIN FTS index setup
├── app/
│   ├── main.py              # FastAPI app factory & lifespan
│   ├── core/                # Settings (.env), logging, URL & path validation
│   ├── db/                  # SQLAlchemy models & ContextRepository queries
│   ├── schemas/             # API & structured agent output schemas
│   ├── services/            # Git clone, AST static analyzer, chunker, diffing
│   ├── agents/              # OpenRouter/Gemini client, LangGraph pipeline, chat
│   └── api/                 # REST + SSE endpoints & per-session execution lock
├── templates/ & static/     # Dashboard HTML, CSS, and JS
├── tests/                   # Unit & FastAPI integration tests
├── Dockerfile
└── docker-compose.yml
```

---

## Screenshots

### Dashboard & Debt Audit
![Dashboard](https://github.com/user-attachments/assets/aa0778f2-c911-4493-b4c4-f793fc3c9a28)

### Autonomous Refactoring
![Success](https://github.com/user-attachments/assets/0d4d430b-12b1-428f-89e9-3f6c6de3ee28)

### Docker Deployment
![Terminal](https://github.com/user-attachments/assets/5cb9d35c-f0a8-4492-9398-51ae1d3b0bf4)
