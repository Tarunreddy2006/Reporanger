"""FastAPI request and response schemas."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class SessionActionRequest(BaseModel):
    """Standard request payload compatible with legacy and new endpoints."""

    session_id: str = Field(min_length=4, max_length=64)
    data: Optional[str] = None
    target_file: Optional[str] = None


class SessionCreateRequest(BaseModel):
    """Payload to create or register a named workspace session."""

    session_id: Optional[str] = Field(default=None, min_length=4, max_length=64)
    title: str = Field(default="New Audit Session", max_length=255)


class SessionRenameRequest(BaseModel):
    """Payload to rename an existing session."""

    title: str = Field(min_length=1, max_length=255)


class SessionSummaryOut(BaseModel):
    """Lightweight session entry for the sidebar list."""

    id: str
    title: str
    status: str
    source_type: Optional[str] = None
    source_url: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class RepoFileOut(BaseModel):
    """Indexed repository file with deterministic AST & debt metrics."""

    relative_path: str
    filename: str
    language: str
    line_count: int
    function_count: int
    class_count: int
    complexity_score: float
    docstring_coverage: float
    debt_score: float
    metrics_json: Dict[str, Any] = Field(default_factory=dict)


class RepoContextOut(BaseModel):
    """Persisted repository ingestion snapshot."""

    repo_name: str
    commit_hash: Optional[str] = None
    branch_name: Optional[str] = None
    file_count: int
    total_lines: int
    total_bytes: int
    avg_debt_score: float
    language_breakdown: Dict[str, int] = Field(default_factory=dict)
    gemini_file_name: Optional[str] = None
    files: List[RepoFileOut] = Field(default_factory=list)


class AnalysisReportOut(BaseModel):
    """Structured technical debt report returned to the UI."""

    id: str
    health_score: int
    target_file_path: str
    summary_markdown: str
    issues_json: List[Dict[str, Any]] = Field(default_factory=list)
    refactoring_plan_json: List[str] = Field(default_factory=list)
    model_used: str
    tokens_used: int
    latency_ms: int
    created_at: datetime


class RefactorArtifactOut(BaseModel):
    """Versioned refactored artifact with diff stats and review verdict."""

    id: str
    version: int
    target_file_path: str
    output_filename: str
    unified_diff: str
    lines_added: int
    lines_removed: int
    verification_passed: bool
    verification_notes: str
    review_score: Optional[int] = None
    created_at: datetime


class AgentTraceOut(BaseModel):
    """Single agent execution trace step."""

    run_id: str
    agent_name: str
    step_name: str
    status: str
    model_name: Optional[str] = None
    output_summary: str
    tokens_used: int
    latency_ms: int
    created_at: datetime


class ChatMessageOut(BaseModel):
    """Persisted chat turn."""

    role: str
    content: str
    tool_calls_json: Optional[List[Dict[str, Any]]] = None
    retrieved_chunks_json: Optional[List[Dict[str, Any]]] = None
    created_at: datetime


class SessionDetailResponse(BaseModel):
    """Full hydrated session state loaded from PostgreSQL on page load or switch."""

    session: SessionSummaryOut
    repository: Optional[RepoContextOut] = None
    analysis: Optional[AnalysisReportOut] = None
    artifact: Optional[RefactorArtifactOut] = None
    artifacts: List[RefactorArtifactOut] = Field(default_factory=list)
    traces: List[AgentTraceOut] = Field(default_factory=list)
    history: List[ChatMessageOut] = Field(default_factory=list)
    # Compatibility fields for simple clients
    file_name: Optional[str] = None
    generated_file: Optional[str] = None


class HealthResponse(BaseModel):
    """Service readiness & health probe response."""

    status: str
    version: str
    database: str
    llm_provider: str
    llm_model: str
    llm_configured: bool
    gemini_configured: bool
