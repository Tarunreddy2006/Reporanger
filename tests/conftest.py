"""Shared pytest fixtures, isolated test DB, sample repo, and mock Gemini client."""

from pathlib import Path
from typing import Any, Dict, List, Optional, Type

import pytest
from fastapi.testclient import TestClient

from app.agents.chat_agent import ChatAgent
from app.agents.llm_client import LLMResult, ToolInvocation
from app.agents.pipeline import RepoRangerOrchestrator
from app.api.routes import (
    get_chat_agent,
    get_context_service,
    get_llm_client,
    get_orchestrator,
)
from app.core.config import Settings
from app.db.base import DatabaseManager, get_db, reset_db_manager
from app.main import create_app
from app.schemas.agents import AnalystOutput, DebtIssue, ReviewerOutput
from app.services.context_service import ContextService


class FakeLLMClient:
    """Deterministic mock implementing LLMClientProtocol for unit & API tests."""

    def __init__(self, fail_first_refactor_syntax: bool = False) -> None:
        self.fail_first_refactor_syntax = fail_first_refactor_syntax
        self.dev_attempts = 0
        self.chat_calls = 0

    def is_configured(self) -> bool:
        return False

    def supports_files_api(self) -> bool:
        return False

    def upload_context_file(self, file_path: Path, display_name: str) -> str:
        return f"files/{display_name}"

    def get_file(self, file_name: str) -> Any:
        return {"name": file_name}

    def generate_structured(
        self,
        *,
        model_name: str,
        system_instruction: str,
        contents: List[Any],
        response_schema: Type[Any],
        temperature: float = 0.2,
    ) -> LLMResult:
        if response_schema is AnalystOutput:
            parsed = AnalystOutput(
                health_score=62,
                target_file_path="legacy_worker.py",
                summary_markdown="### Architectural Audit\n`legacy_worker.py` has bare except clauses and missing docstrings.",
                issues=[
                    DebtIssue(
                        severity="high",
                        category="error_handling",
                        file_path="legacy_worker.py",
                        line_number=12,
                        title="Bare except block swallows errors",
                        description="Using bare except masks KeyboardInterrupt and ValueError.",
                        recommendation="Catch specific exceptions and log context.",
                    )
                ],
                refactoring_plan=[
                    "Add module and function docstrings with type annotations",
                    "Replace bare except blocks with explicit exception handling",
                ],
            )
            return LLMResult(parsed=parsed, tokens_used=320, latency_ms=42)

        if response_schema is ReviewerOutput:
            parsed = ReviewerOutput(
                approved=True,
                review_score=94,
                feedback="Clean refactoring with type hints, docstrings, and explicit error handling.",
                blocking_issues=[],
            )
            return LLMResult(parsed=parsed, tokens_used=180, latency_ms=28)

        return LLMResult(text="{}", tokens_used=50, latency_ms=10)

    def generate_with_tools(
        self,
        *,
        model_name: str,
        system_instruction: str,
        contents: List[Any],
        function_declarations: List[Dict[str, Any]],
        mode: str = "AUTO",
        temperature: float = 0.2,
    ) -> LLMResult:
        if mode == "ANY":
            self.dev_attempts += 1
            if self.fail_first_refactor_syntax and self.dev_attempts == 1:
                bad_code = "def broken_syntax(:\n    pass\n"
                return LLMResult(
                    tool_calls=[
                        ToolInvocation(
                            name="save_code_tool",
                            args={"filename": "legacy_worker.py", "content": bad_code},
                        )
                    ],
                    tokens_used=200,
                    latency_ms=30,
                )

            clean_code = (
                '"""Refactored worker module with explicit error handling."""\n\n'
                "def process_items(items: list[int]) -> int:\n"
                '    """Sum positive integer items safely."""\n'
                "    total = 0\n"
                "    for item in items:\n"
                "        if item > 0:\n"
                "            total += item\n"
                "    return total\n"
            )
            return LLMResult(
                tool_calls=[
                    ToolInvocation(
                        name="save_code_tool",
                        args={"filename": "legacy_worker.py", "content": clean_code},
                    )
                ],
                tokens_used=450,
                latency_ms=55,
            )

        self.chat_calls += 1
        return LLMResult(
            text="Based on the PostgreSQL audit, `legacy_worker.py` was refactored to remove bare excepts.",
            tool_calls=[],
            tokens_used=140,
            latency_ms=22,
        )


@pytest.fixture()
def fake_llm() -> FakeLLMClient:
    """Provide default deterministic FakeLLMClient."""
    return FakeLLMClient(fail_first_refactor_syntax=False)


@pytest.fixture()
def fake_llm_retry() -> FakeLLMClient:
    """Provide FakeLLMClient that emits invalid Python syntax on first attempt."""
    return FakeLLMClient(fail_first_refactor_syntax=True)


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    """Create isolated settings pointing to a temporary SQLite DB and output dir."""
    db_path = tmp_path / "test_reporanger.db"
    return Settings(
        _env_file=None,
        gemini_api_key="",
        api_key="",
        database_url=f"sqlite:///{db_path.as_posix()}",
        auto_create_tables=False,
        output_dir=tmp_path / "ai_agents",
        temp_clone_dir=tmp_path / "cloned_repos",
        context_cache_dir=tmp_path / "context_cache",
        max_refactor_retries=2,
    )


@pytest.fixture()
def db_manager(test_settings: Settings) -> DatabaseManager:
    """Provide initialized DatabaseManager with clean schema."""
    mgr = DatabaseManager(database_url=test_settings.database_url)
    mgr.create_tables()
    yield mgr
    mgr.close()


@pytest.fixture()
def sample_repo(tmp_path: Path) -> Path:
    """Create a realistic sample multi-file repository on disk."""
    repo_dir = tmp_path / "sample_repo"
    repo_dir.mkdir(parents=True, exist_ok=True)

    (repo_dir / "legacy_worker.py").write_text(
        "def process_items(items):\n"
        "    total = 0\n"
        "    for x in items:\n"
        "        try:\n"
        "            if x > 0:\n"
        "                total += x\n"
        "        except:\n"
        "            pass\n"
        "    return total\n",
        encoding="utf-8",
    )
    (repo_dir / "helpers.py").write_text(
        '"""Utility module."""\n\n'
        "def greet(name: str) -> str:\n"
        '    """Return greeting."""\n'
        '    return f"Hello, {name}"\n',
        encoding="utf-8",
    )
    (repo_dir / "README.md").write_text("# Sample Repo\nDemo project.\n", encoding="utf-8")
    return repo_dir


@pytest.fixture()
def api_client(test_settings: Settings, monkeypatch: pytest.MonkeyPatch):
    """FastAPI TestClient wired to isolated DB and FakeLLMClient."""
    from app.core.config import get_settings

    monkeypatch.setenv("DATABASE_URL", test_settings.database_url)
    get_settings.cache_clear()
    mgr = reset_db_manager(test_settings.database_url)
    mgr.create_tables()

    fake_llm = FakeLLMClient()
    ctx_svc = ContextService(test_settings)
    orchestrator = RepoRangerOrchestrator(
        settings=test_settings, llm_client=fake_llm, context_service=ctx_svc
    )
    chat_agent = ChatAgent(
        settings=test_settings, llm_client=fake_llm, context_service=ctx_svc
    )

    app = create_app()

    def override_db():
        session = mgr.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    app.dependency_overrides[get_context_service] = lambda: ctx_svc
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    app.dependency_overrides[get_chat_agent] = lambda: chat_agent

    with TestClient(app) as client:
        yield client

    app.dependency_overrides.clear()
    mgr.close()
    get_settings.cache_clear()
