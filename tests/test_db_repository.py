"""Database repository tests covering context storage, chunk FTS, artifacts, and Alembic."""

from pathlib import Path

from alembic import command
from alembic.config import Config

from app.db.base import DatabaseManager
from app.db.repository import ContextRepository
from app.services.context_service import ContextService


def test_alembic_initial_migration_runs_cleanly(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_check.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file.as_posix()}")

    # Override env settings url via monkeypatch-like config check
    import os

    prev = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_file.as_posix()}"
    try:
        from app.core.config import get_settings

        get_settings.cache_clear()
        command.upgrade(cfg, "head")
    finally:
        if prev is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev
        get_settings.cache_clear()

    assert db_file.exists()


def test_repository_persists_context_chunks_and_cascade_deletes(
    db_manager: DatabaseManager, test_settings, sample_repo: Path, fake_llm
) -> None:
    ctx_svc = ContextService(test_settings)
    llm = fake_llm

    with db_manager.session_scope() as db:
        repo = ContextRepository(db)
        assert repo.check_health() is True

        ctx = ctx_svc.ingest_repository(
            session_id="sess_db_001",
            source=str(sample_repo),
            repo=repo,
            llm_client=llm,
        )
        assert ctx.file_count == 3
        assert ctx.total_lines > 0

        files = repo.get_repo_files(ctx.id)
        assert files[0].relative_path == "legacy_worker.py"  # Highest debt score first

        chunks = repo.search_code_chunks("sess_db_001", "process_items", limit=5)
        assert len(chunks) >= 1
        assert chunks[0].relative_path == "legacy_worker.py"
        assert chunks[0].symbol_name == "process_items"

        art1 = repo.save_refactor_artifact(
            session_id="sess_db_001",
            analysis_id=None,
            target_file_path="legacy_worker.py",
            output_filename="legacy_worker.py",
            original_content="x = 1",
            refactored_content="x: int = 1",
            unified_diff="--- a\n+++ b\n-x = 1\n+x: int = 1\n",
            lines_added=1,
            lines_removed=1,
            verification_passed=True,
            verification_notes="ok",
            review_score=95,
        )
        art2 = repo.save_refactor_artifact(
            session_id="sess_db_001",
            analysis_id=None,
            target_file_path="legacy_worker.py",
            output_filename="legacy_worker.py",
            original_content="x = 1",
            refactored_content="x: int = 2",
            unified_diff="",
            lines_added=1,
            lines_removed=1,
            verification_passed=True,
            verification_notes="v2",
            review_score=98,
        )
        assert art1.version == 1
        assert art2.version == 2

        assert repo.delete_session("sess_db_001") is True
        assert repo.get_repository_context("sess_db_001") is None
