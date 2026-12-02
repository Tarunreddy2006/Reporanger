"""Initial Repo-Ranger PostgreSQL schema with FTS GIN index.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-02 08:30:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=None), "postgresql")


def upgrade() -> None:
    """Create persistent tables for sessions, contexts, chunks, reports, artifacts, traces, and chat."""
    op.create_table(
        "sessions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("active_model", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sessions_status", "sessions", ["status"])

    op.create_table(
        "repository_contexts",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(length=64),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("repo_name", sa.String(length=255), nullable=False),
        sa.Column("commit_hash", sa.String(length=64), nullable=True),
        sa.Column("branch_name", sa.String(length=128), nullable=True),
        sa.Column("file_count", sa.Integer(), nullable=False),
        sa.Column("total_lines", sa.Integer(), nullable=False),
        sa.Column("total_bytes", sa.Integer(), nullable=False),
        sa.Column("avg_debt_score", sa.Float(), nullable=False),
        sa.Column("language_breakdown", _json_type(), nullable=False),
        sa.Column("full_context_blob", sa.Text(), nullable=False),
        sa.Column("gemini_file_name", sa.String(length=255), nullable=True),
        sa.Column("gemini_file_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_repository_contexts_session_id", "repository_contexts", ["session_id"])

    op.create_table(
        "repo_files",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "context_id",
            sa.String(length=64),
            sa.ForeignKey("repository_contexts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("relative_path", sa.String(length=512), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("extension", sa.String(length=32), nullable=False),
        sa.Column("language", sa.String(length=64), nullable=False),
        sa.Column("sha256_hash", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("line_count", sa.Integer(), nullable=False),
        sa.Column("function_count", sa.Integer(), nullable=False),
        sa.Column("class_count", sa.Integer(), nullable=False),
        sa.Column("complexity_score", sa.Float(), nullable=False),
        sa.Column("docstring_coverage", sa.Float(), nullable=False),
        sa.Column("debt_score", sa.Float(), nullable=False),
        sa.Column("metrics_json", _json_type(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
    )
    op.create_index("ix_repo_files_context_debt", "repo_files", ["context_id", "debt_score"])
    op.create_index("ix_repo_files_context_path", "repo_files", ["context_id", "relative_path"])

    op.create_table(
        "code_chunks",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "context_id",
            sa.String(length=64),
            sa.ForeignKey("repository_contexts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "file_id",
            sa.String(length=64),
            sa.ForeignKey("repo_files.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("relative_path", sa.String(length=512), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("symbol_name", sa.String(length=255), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_estimate", sa.Integer(), nullable=False),
    )
    op.create_index("ix_code_chunks_context_id", "code_chunks", ["context_id"])

    op.create_table(
        "analysis_reports",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(length=64),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("health_score", sa.Integer(), nullable=False),
        sa.Column("target_file_path", sa.String(length=512), nullable=False),
        sa.Column("summary_markdown", sa.Text(), nullable=False),
        sa.Column("issues_json", _json_type(), nullable=False),
        sa.Column("refactoring_plan_json", _json_type(), nullable=False),
        sa.Column("model_used", sa.String(length=64), nullable=False),
        sa.Column("tokens_used", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_analysis_reports_session_id", "analysis_reports", ["session_id"])

    op.create_table(
        "refactor_artifacts",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(length=64),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "analysis_id",
            sa.String(length=64),
            sa.ForeignKey("analysis_reports.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("target_file_path", sa.String(length=512), nullable=False),
        sa.Column("output_filename", sa.String(length=255), nullable=False),
        sa.Column("original_content", sa.Text(), nullable=False),
        sa.Column("refactored_content", sa.Text(), nullable=False),
        sa.Column("unified_diff", sa.Text(), nullable=False),
        sa.Column("lines_added", sa.Integer(), nullable=False),
        sa.Column("lines_removed", sa.Integer(), nullable=False),
        sa.Column("verification_passed", sa.Boolean(), nullable=False),
        sa.Column("verification_notes", sa.Text(), nullable=False),
        sa.Column("review_score", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_refactor_artifacts_session_ver", "refactor_artifacts", ["session_id", "version"]
    )

    op.create_table(
        "agent_traces",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(length=64),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("agent_name", sa.String(length=64), nullable=False),
        sa.Column("step_name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("model_name", sa.String(length=64), nullable=True),
        sa.Column("input_summary", sa.Text(), nullable=False),
        sa.Column("output_summary", sa.Text(), nullable=False),
        sa.Column("tokens_used", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_traces_session_run", "agent_traces", ["session_id", "run_id"])

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(length=64),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("tool_calls_json", _json_type(), nullable=True),
        sa.Column("retrieved_chunks_json", _json_type(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_chat_messages_session_created", "chat_messages", ["session_id", "created_at"]
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_code_chunks_fts "
            "ON code_chunks USING gin (to_tsvector('english', content))"
        )


def downgrade() -> None:
    """Drop all Repo-Ranger tables."""
    op.drop_table("chat_messages")
    op.drop_table("agent_traces")
    op.drop_table("refactor_artifacts")
    op.drop_table("analysis_reports")
    op.drop_table("code_chunks")
    op.drop_table("repo_files")
    op.drop_table("repository_contexts")
    op.drop_table("sessions")
