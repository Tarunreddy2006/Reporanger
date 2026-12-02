"""SQLAlchemy 2.0 ORM models for persistent Repo-Ranger context and agent telemetry."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import uuid

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONVariant


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    """Generate a compact UUID string identifier."""
    return uuid.uuid4().hex


class AnalysisSession(Base):
    """Top-level workspace session tied to a repository and conversation history."""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), default="New Session", nullable=False)
    source_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="idle", nullable=False, index=True)
    active_model: Mapped[str] = mapped_column(
        String(64), default="gemini-2.5-pro", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    repository_context: Mapped[Optional["RepositoryContext"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        uselist=False,
    )
    analysis_reports: Mapped[List["AnalysisReport"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="AnalysisReport.created_at.desc()",
    )
    refactor_artifacts: Mapped[List["RefactorArtifact"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="RefactorArtifact.version.desc()",
    )
    agent_traces: Mapped[List["AgentTrace"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="AgentTrace.created_at.asc()",
    )
    chat_messages: Mapped[List["ChatMessage"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ChatMessage.created_at.asc()",
    )


class RepositoryContext(Base):
    """Ingested repository snapshot, metadata, and cached Gemini File URI."""

    __tablename__ = "repository_contexts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    repo_name: Mapped[str] = mapped_column(String(255), nullable=False)
    commit_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    branch_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    file_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_lines: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    avg_debt_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    language_breakdown: Mapped[Dict[str, int]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    full_context_blob: Mapped[str] = mapped_column(Text, default="", nullable=False)
    gemini_file_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    gemini_file_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    session: Mapped["AnalysisSession"] = relationship(back_populates="repository_context")
    files: Mapped[List["RepoFile"]] = relationship(
        back_populates="context",
        cascade="all, delete-orphan",
        order_by="RepoFile.debt_score.desc()",
    )
    chunks: Mapped[List["CodeChunk"]] = relationship(
        back_populates="context",
        cascade="all, delete-orphan",
    )


class RepoFile(Base):
    """Normalized source file entry with deterministic AST/static debt metrics."""

    __tablename__ = "repo_files"
    __table_args__ = (
        Index("ix_repo_files_context_debt", "context_id", "debt_score"),
        Index("ix_repo_files_context_path", "context_id", "relative_path"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    context_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repository_contexts.id", ondelete="CASCADE"),
        nullable=False,
    )
    relative_path: Mapped[str] = mapped_column(String(512), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    extension: Mapped[str] = mapped_column(String(32), nullable=False)
    language: Mapped[str] = mapped_column(String(64), nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    function_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    class_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    complexity_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    docstring_coverage: Mapped[float] = mapped_column(Float, default=100.0, nullable=False)
    debt_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    metrics_json: Mapped[Dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)

    context: Mapped["RepositoryContext"] = relationship(back_populates="files")
    chunks: Mapped[List["CodeChunk"]] = relationship(
        back_populates="repo_file",
        cascade="all, delete-orphan",
    )


class CodeChunk(Base):
    """Line-bounded source code chunk indexed for PostgreSQL Full-Text Search (RAG)."""

    __tablename__ = "code_chunks"
    __table_args__ = (Index("ix_code_chunks_context_id", "context_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    context_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repository_contexts.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repo_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    relative_path: Mapped[str] = mapped_column(String(512), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    symbol_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    start_line: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    context: Mapped["RepositoryContext"] = relationship(back_populates="chunks")
    repo_file: Mapped["RepoFile"] = relationship(back_populates="chunks")


class AnalysisReport(Base):
    """Structured technical debt audit generated by the Analyst Agent."""

    __tablename__ = "analysis_reports"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    health_score: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    target_file_path: Mapped[str] = mapped_column(String(512), nullable=False)
    summary_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    issues_json: Mapped[List[Dict[str, Any]]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )
    refactoring_plan_json: Mapped[List[str]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )
    model_used: Mapped[str] = mapped_column(String(64), nullable=False)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    session: Mapped["AnalysisSession"] = relationship(back_populates="analysis_reports")


class RefactorArtifact(Base):
    """Versioned refactored code file, unified diff, and Reviewer verification status."""

    __tablename__ = "refactor_artifacts"
    __table_args__ = (Index("ix_refactor_artifacts_session_ver", "session_id", "version"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    analysis_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("analysis_reports.id", ondelete="SET NULL"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    target_file_path: Mapped[str] = mapped_column(String(512), nullable=False)
    output_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    original_content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    refactored_content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    unified_diff: Mapped[str] = mapped_column(Text, default="", nullable=False)
    lines_added: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lines_removed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    verification_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verification_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    review_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    session: Mapped["AnalysisSession"] = relationship(back_populates="refactor_artifacts")


class AgentTrace(Base):
    """Execution telemetry row per LangGraph node / agent step."""

    __tablename__ = "agent_traces"
    __table_args__ = (Index("ix_agent_traces_session_run", "session_id", "run_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False)
    step_name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    input_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    output_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    session: Mapped["AnalysisSession"] = relationship(back_populates="agent_traces")


class ChatMessage(Base):
    """Persisted multi-turn conversation message with retrieved context citations."""

    __tablename__ = "chat_messages"
    __table_args__ = (Index("ix_chat_messages_session_created", "session_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    tool_calls_json: Mapped[Optional[List[Dict[str, Any]]]] = mapped_column(
        JSONVariant, nullable=True
    )
    retrieved_chunks_json: Mapped[Optional[List[Dict[str, Any]]]] = mapped_column(
        JSONVariant, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    session: Mapped["AnalysisSession"] = relationship(back_populates="chat_messages")
