"""Tests for the LangGraph multi-agent orchestration pipeline and self-healing retry loop."""

from pathlib import Path

from app.agents.pipeline import RepoRangerOrchestrator
from app.db.base import DatabaseManager
from app.db.repository import ContextRepository
from app.services.context_service import ContextService


def test_langgraph_pipeline_retries_after_ast_syntax_failure(
    db_manager: DatabaseManager, test_settings, sample_repo: Path, fake_llm_retry
) -> None:
    fake_llm = fake_llm_retry
    ctx_svc = ContextService(test_settings)
    orchestrator = RepoRangerOrchestrator(
        settings=test_settings, llm_client=fake_llm, context_service=ctx_svc
    )
    events = []

    with db_manager.session_scope() as db:
        repo = ContextRepository(db)
        ctx_svc.ingest_repository(
            session_id="sess_lg_retry",
            source=str(sample_repo),
            repo=repo,
            llm_client=fake_llm,
        )
        report, artifact = orchestrator.run_full_pipeline(
            session_id="sess_lg_retry",
            repo=repo,
            emit_event=events.append,
        )

        traces = repo.list_agent_traces("sess_lg_retry")
        dev_traces = [t for t in traces if t.agent_name == "developer"]
        rev_traces = [t for t in traces if t.agent_name == "reviewer"]

        assert fake_llm.dev_attempts == 2  # Retried once after AST rejection!
        assert len(dev_traces) == 2
        assert len(rev_traces) == 2
        assert rev_traces[0].status == "retried"
        assert rev_traces[1].status == "completed"
        assert report.health_score == 62
        assert artifact.verification_passed is True
        assert artifact.review_score == 94
        assert artifact.lines_added > 0
        assert (test_settings.output_dir / "legacy_worker.py").exists()
        assert any(e["event"] == "refactor_complete" for e in events)
