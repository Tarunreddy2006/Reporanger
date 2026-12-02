"""Repository / Data Access Object layer encapsulating PostgreSQL & SQLAlchemy operations."""

from datetime import datetime
import re
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.db.models import (
    AgentTrace,
    AnalysisReport,
    AnalysisSession,
    ChatMessage,
    CodeChunk,
    RefactorArtifact,
    RepoFile,
    RepositoryContext,
    utc_now,
)


class ContextRepository:
    """Encapsulates all database persistence and retrieval queries for Repo-Ranger."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def check_health(self) -> bool:
        """Verify database connectivity via a lightweight SELECT 1 query."""
        self.db.execute(text("SELECT 1"))
        return True

    # ------------------------------------------------------------------
    # Session Management
    # ------------------------------------------------------------------

    def get_session(self, session_id: str) -> Optional[AnalysisSession]:
        """Fetch an AnalysisSession by primary key."""
        return self.db.get(AnalysisSession, session_id)

    def get_or_create_session(
        self, session_id: str, title: Optional[str] = None
    ) -> AnalysisSession:
        """Fetch an existing session or create a new persisted row."""
        session = self.get_session(session_id)
        if session is None:
            session = AnalysisSession(
                id=session_id,
                title=title or "New Session",
                status="idle",
            )
            self.db.add(session)
            self.db.flush()
        elif title and session.title != title:
            session.title = title
            session.updated_at = utc_now()
            self.db.flush()
        return session

    def list_sessions(self, limit: int = 50) -> List[AnalysisSession]:
        """List recent sessions ordered by most recently updated."""
        stmt = (
            select(AnalysisSession)
            .order_by(AnalysisSession.updated_at.desc())
            .limit(limit)
        )
        return list(self.db.scalars(stmt).all())

    def update_session_status(
        self,
        session_id: str,
        status: str,
        *,
        title: Optional[str] = None,
        source_type: Optional[str] = None,
        source_url: Optional[str] = None,
    ) -> AnalysisSession:
        """Update session status and optional metadata fields."""
        session = self.get_or_create_session(session_id)
        session.status = status
        if title is not None:
            session.title = title
        if source_type is not None:
            session.source_type = source_type
        if source_url is not None:
            session.source_url = source_url
        session.updated_at = utc_now()
        self.db.flush()
        return session

    def delete_session(self, session_id: str) -> bool:
        """Delete a single session and cascade all child records."""
        session = self.get_session(session_id)
        if session is None:
            return False
        self.db.delete(session)
        self.db.flush()
        return True

    def clear_all_sessions(self) -> int:
        """Delete all sessions from the database and return count deleted."""
        sessions = self.list_sessions(limit=1000)
        count = len(sessions)
        for sess in sessions:
            self.db.delete(sess)
        self.db.flush()
        return count

    # ------------------------------------------------------------------
    # Repository Context, Files & Code Chunks
    # ------------------------------------------------------------------

    def save_repository_context(
        self,
        *,
        session_id: str,
        repo_name: str,
        commit_hash: Optional[str],
        branch_name: Optional[str],
        file_count: int,
        total_lines: int,
        total_bytes: int,
        avg_debt_score: float,
        language_breakdown: Dict[str, int],
        full_context_blob: str,
        gemini_file_name: Optional[str],
        gemini_file_expires_at: Optional[datetime],
        files_payload: List[Dict[str, Any]],
        chunks_payload: List[Dict[str, Any]],
    ) -> RepositoryContext:
        """Persist a complete repository context snapshot, files, and indexed chunks."""
        self.get_or_create_session(session_id, title=repo_name)

        existing = self.get_repository_context(session_id)
        if existing is not None:
            self.db.delete(existing)
            self.db.flush()

        ctx = RepositoryContext(
            session_id=session_id,
            repo_name=repo_name,
            commit_hash=commit_hash,
            branch_name=branch_name,
            file_count=file_count,
            total_lines=total_lines,
            total_bytes=total_bytes,
            avg_debt_score=avg_debt_score,
            language_breakdown=language_breakdown,
            full_context_blob=full_context_blob,
            gemini_file_name=gemini_file_name,
            gemini_file_expires_at=gemini_file_expires_at,
        )
        self.db.add(ctx)
        self.db.flush()

        path_to_file_id: Dict[str, str] = {}
        for f_data in files_payload:
            repo_file = RepoFile(
                context_id=ctx.id,
                relative_path=f_data["relative_path"],
                filename=f_data["filename"],
                extension=f_data["extension"],
                language=f_data["language"],
                sha256_hash=f_data["sha256_hash"],
                size_bytes=f_data["size_bytes"],
                line_count=f_data["line_count"],
                function_count=f_data["function_count"],
                class_count=f_data["class_count"],
                complexity_score=f_data["complexity_score"],
                docstring_coverage=f_data["docstring_coverage"],
                debt_score=f_data["debt_score"],
                metrics_json=f_data.get("metrics_json", {}),
                content=f_data["content"],
            )
            self.db.add(repo_file)
            self.db.flush()
            path_to_file_id[repo_file.relative_path] = repo_file.id

        for c_data in chunks_payload:
            file_id = path_to_file_id.get(c_data["relative_path"])
            if not file_id:
                continue
            chunk = CodeChunk(
                context_id=ctx.id,
                file_id=file_id,
                relative_path=c_data["relative_path"],
                chunk_index=c_data["chunk_index"],
                symbol_name=c_data.get("symbol_name"),
                start_line=c_data["start_line"],
                end_line=c_data["end_line"],
                content=c_data["content"],
                token_estimate=c_data["token_estimate"],
            )
            self.db.add(chunk)

        self.db.flush()
        return ctx

    def get_repository_context(self, session_id: str) -> Optional[RepositoryContext]:
        """Return the ingested RepositoryContext for a session."""
        stmt = select(RepositoryContext).where(
            RepositoryContext.session_id == session_id
        )
        return self.db.scalar(stmt)

    def update_gemini_file_cache(
        self,
        context_id: str,
        gemini_file_name: Optional[str],
        gemini_file_expires_at: Optional[datetime],
    ) -> None:
        """Update cached Gemini Files API metadata after upload or re-hydration."""
        ctx = self.db.get(RepositoryContext, context_id)
        if ctx is not None:
            ctx.gemini_file_name = gemini_file_name
            ctx.gemini_file_expires_at = gemini_file_expires_at
            self.db.flush()

    def get_repo_files(self, context_id: str, limit: int = 200) -> List[RepoFile]:
        """Fetch indexed files ordered from highest technical debt score to lowest."""
        stmt = (
            select(RepoFile)
            .where(RepoFile.context_id == context_id)
            .order_by(RepoFile.debt_score.desc(), RepoFile.line_count.desc())
            .limit(limit)
        )
        return list(self.db.scalars(stmt).all())

    def get_repo_file_by_path(
        self, context_id: str, relative_path: str
    ) -> Optional[RepoFile]:
        """Fetch a single indexed RepoFile by relative path or filename fallback."""
        normalized = relative_path.replace("\\", "/").lstrip("./")
        stmt = select(RepoFile).where(
            RepoFile.context_id == context_id,
            RepoFile.relative_path == normalized,
        )
        match = self.db.scalar(stmt)
        if match is not None:
            return match

        # Fallback: match by basename if agent omitted directory prefix
        stmt_name = select(RepoFile).where(
            RepoFile.context_id == context_id,
            RepoFile.filename == normalized.split("/")[-1],
        )
        return self.db.scalar(stmt_name)

    def search_code_chunks(
        self, session_id: str, query: str, limit: int = 5
    ) -> List[CodeChunk]:
        """Search indexed code chunks using PostgreSQL FTS or dialect-safe keyword ranking."""
        ctx = self.get_repository_context(session_id)
        if ctx is None:
            return []

        cleaned = query.strip()
        if not cleaned:
            stmt = (
                select(CodeChunk)
                .where(CodeChunk.context_id == ctx.id)
                .order_by(CodeChunk.chunk_index.asc())
                .limit(limit)
            )
            return list(self.db.scalars(stmt).all())

        dialect = self.db.bind.dialect.name if self.db.bind is not None else "sqlite"
        if dialect == "postgresql":
            ts_vector = func.to_tsvector("english", CodeChunk.content)
            ts_query = func.plainto_tsquery("english", cleaned)
            rank = func.ts_rank(ts_vector, ts_query)
            stmt = (
                select(CodeChunk)
                .where(CodeChunk.context_id == ctx.id, ts_vector.op("@@")(ts_query))
                .order_by(rank.desc())
                .limit(limit)
            )
            results = list(self.db.scalars(stmt).all())
            if results:
                return results

        # Portable keyword-scoring fallback (used on SQLite tests or when exact stem missed)
        tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]{2,}", cleaned)]
        all_chunks = list(
            self.db.scalars(
                select(CodeChunk).where(CodeChunk.context_id == ctx.id)
            ).all()
        )
        if not tokens:
            return all_chunks[:limit]

        scored: List[tuple[int, CodeChunk]] = []
        for chunk in all_chunks:
            haystack = f"{chunk.relative_path} {chunk.symbol_name or ''} {chunk.content}".lower()
            score = sum(haystack.count(tok) for tok in tokens)
            if score > 0:
                scored.append((score, chunk))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [chunk for _, chunk in scored[:limit]]

    # ------------------------------------------------------------------
    # Analysis Reports & Refactor Artifacts
    # ------------------------------------------------------------------

    def save_analysis_report(
        self,
        *,
        session_id: str,
        health_score: int,
        target_file_path: str,
        summary_markdown: str,
        issues_json: List[Dict[str, Any]],
        refactoring_plan_json: List[str],
        model_used: str,
        tokens_used: int = 0,
        latency_ms: int = 0,
    ) -> AnalysisReport:
        """Persist a structured technical debt audit report."""
        report = AnalysisReport(
            session_id=session_id,
            health_score=max(0, min(100, health_score)),
            target_file_path=target_file_path,
            summary_markdown=summary_markdown,
            issues_json=issues_json,
            refactoring_plan_json=refactoring_plan_json,
            model_used=model_used,
            tokens_used=tokens_used,
            latency_ms=latency_ms,
        )
        self.db.add(report)
        self.db.flush()
        return report

    def get_latest_analysis(self, session_id: str) -> Optional[AnalysisReport]:
        """Return the newest AnalysisReport for a session."""
        stmt = (
            select(AnalysisReport)
            .where(AnalysisReport.session_id == session_id)
            .order_by(AnalysisReport.created_at.desc())
            .limit(1)
        )
        return self.db.scalar(stmt)

    def save_refactor_artifact(
        self,
        *,
        session_id: str,
        analysis_id: Optional[str],
        target_file_path: str,
        output_filename: str,
        original_content: str,
        refactored_content: str,
        unified_diff: str,
        lines_added: int,
        lines_removed: int,
        verification_passed: bool,
        verification_notes: str,
        review_score: Optional[int] = None,
    ) -> RefactorArtifact:
        """Persist a new versioned refactored file artifact and diff."""
        latest = self.get_latest_artifact(session_id)
        next_version = (latest.version + 1) if latest is not None else 1

        artifact = RefactorArtifact(
            session_id=session_id,
            analysis_id=analysis_id,
            version=next_version,
            target_file_path=target_file_path,
            output_filename=output_filename,
            original_content=original_content,
            refactored_content=refactored_content,
            unified_diff=unified_diff,
            lines_added=lines_added,
            lines_removed=lines_removed,
            verification_passed=verification_passed,
            verification_notes=verification_notes,
            review_score=review_score,
        )
        self.db.add(artifact)
        self.db.flush()
        return artifact

    def get_latest_artifact(self, session_id: str) -> Optional[RefactorArtifact]:
        """Return the latest RefactorArtifact for a session."""
        stmt = (
            select(RefactorArtifact)
            .where(RefactorArtifact.session_id == session_id)
            .order_by(RefactorArtifact.version.desc())
            .limit(1)
        )
        return self.db.scalar(stmt)

    def list_artifacts(self, session_id: str) -> List[RefactorArtifact]:
        """List all artifact versions produced in a session."""
        stmt = (
            select(RefactorArtifact)
            .where(RefactorArtifact.session_id == session_id)
            .order_by(RefactorArtifact.version.desc())
        )
        return list(self.db.scalars(stmt).all())

    # ------------------------------------------------------------------
    # Agent Telemetry & Chat History
    # ------------------------------------------------------------------

    def add_agent_trace(
        self,
        *,
        session_id: str,
        run_id: str,
        agent_name: str,
        step_name: str,
        status: str,
        model_name: Optional[str] = None,
        input_summary: str = "",
        output_summary: str = "",
        tokens_used: int = 0,
        latency_ms: int = 0,
    ) -> AgentTrace:
        """Record an agent pipeline execution step in PostgreSQL."""
        trace = AgentTrace(
            session_id=session_id,
            run_id=run_id,
            agent_name=agent_name,
            step_name=step_name,
            status=status,
            model_name=model_name,
            input_summary=input_summary,
            output_summary=output_summary,
            tokens_used=tokens_used,
            latency_ms=latency_ms,
        )
        self.db.add(trace)
        self.db.flush()
        return trace

    def list_agent_traces(
        self, session_id: str, limit: int = 100
    ) -> List[AgentTrace]:
        """Fetch chronological agent execution traces for a session."""
        stmt = (
            select(AgentTrace)
            .where(AgentTrace.session_id == session_id)
            .order_by(AgentTrace.created_at.asc())
            .limit(limit)
        )
        return list(self.db.scalars(stmt).all())

    def add_chat_message(
        self,
        *,
        session_id: str,
        role: str,
        content: str,
        tool_calls_json: Optional[List[Dict[str, Any]]] = None,
        retrieved_chunks_json: Optional[List[Dict[str, Any]]] = None,
    ) -> ChatMessage:
        """Append a message to persisted session conversation history."""
        self.get_or_create_session(session_id)
        msg = ChatMessage(
            session_id=session_id,
            role=role,
            content=content,
            tool_calls_json=tool_calls_json,
            retrieved_chunks_json=retrieved_chunks_json,
        )
        self.db.add(msg)
        session = self.get_session(session_id)
        if session is not None:
            session.updated_at = utc_now()
        self.db.flush()
        return msg

    def list_chat_messages(
        self, session_id: str, limit: int = 100
    ) -> List[ChatMessage]:
        """Fetch persisted chat messages in chronological order."""
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.asc())
            .limit(limit)
        )
        return list(self.db.scalars(stmt).all())

    def clear_chat_messages(self, session_id: str) -> None:
        """Delete chat history for a session (utility method)."""
        self.db.execute(
            delete(ChatMessage).where(ChatMessage.session_id == session_id)
        )
        self.db.flush()
