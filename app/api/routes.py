"""FastAPI REST and Server-Sent Events (SSE) routes backed by PostgreSQL."""

from contextlib import contextmanager
import json
import queue
import threading
from typing import Any, Dict, Iterator, List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.chat_agent import ChatAgent
from app.agents.llm_client import LLMClientProtocol, create_llm_client
from app.agents.pipeline import RepoRangerOrchestrator
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.security import safe_resolve_within, validate_session_id
from app.db.base import get_db, get_db_manager
from app.db.models import RefactorArtifact
from app.db.repository import ContextRepository
from app.schemas.api import (
    AgentTraceOut,
    AnalysisReportOut,
    ChatMessageOut,
    HealthResponse,
    RefactorArtifactOut,
    RepoContextOut,
    RepoFileOut,
    SessionActionRequest,
    SessionCreateRequest,
    SessionDetailResponse,
    SessionRenameRequest,
    SessionSummaryOut,
)
from app.services.context_service import ContextService

logger = get_logger(__name__)
router = APIRouter()

_SESSION_LOCKS_GUARD = threading.Lock()
_SESSION_LOCKS: Dict[str, threading.Lock] = {}


def _acquire_session_execution(session_id: str) -> threading.Lock:
    """Acquire a non-blocking per-session execution lock or raise HTTP 409."""
    try:
        validate_session_id(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with _SESSION_LOCKS_GUARD:
        lock = _SESSION_LOCKS.setdefault(session_id, threading.Lock())

    if not lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail="A pipeline or ingestion job is already running for this session. Please wait for it to finish.",
        )
    return lock


@contextmanager
def _session_execution_guard(session_id: str) -> Iterator[None]:
    """Context manager guaranteeing exclusive per-session pipeline/ingest execution."""
    lock = _acquire_session_execution(session_id)
    try:
        yield
    finally:
        lock.release()


def get_llm_client(settings: Settings = Depends(get_settings)) -> LLMClientProtocol:
    """Provide configured LLM client dependency (OpenRouter or Gemini)."""
    return create_llm_client(settings)


def get_context_service(settings: Settings = Depends(get_settings)) -> ContextService:
    """Provide ContextService dependency."""
    return ContextService(settings)


def get_orchestrator(
    settings: Settings = Depends(get_settings),
    llm_client: LLMClientProtocol = Depends(get_llm_client),
    context_service: ContextService = Depends(get_context_service),
) -> RepoRangerOrchestrator:
    """Provide RepoRangerOrchestrator dependency (overridable in tests)."""
    return RepoRangerOrchestrator(
        settings=settings,
        llm_client=llm_client,
        context_service=context_service,
    )


def get_chat_agent(
    settings: Settings = Depends(get_settings),
    llm_client: LLMClientProtocol = Depends(get_llm_client),
    context_service: ContextService = Depends(get_context_service),
) -> ChatAgent:
    """Provide ChatAgent dependency (overridable in tests)."""
    return ChatAgent(
        settings=settings,
        llm_client=llm_client,
        context_service=context_service,
    )


def _serialize_artifact(art: RefactorArtifact) -> RefactorArtifactOut:
    return RefactorArtifactOut(
        id=art.id,
        version=art.version,
        target_file_path=art.target_file_path,
        output_filename=art.output_filename,
        unified_diff=art.unified_diff,
        lines_added=art.lines_added,
        lines_removed=art.lines_removed,
        verification_passed=art.verification_passed,
        verification_notes=art.verification_notes,
        review_score=art.review_score,
        created_at=art.created_at,
    )


def _build_session_detail(session_id: str, repo: ContextRepository) -> SessionDetailResponse:
    sess = repo.get_or_create_session(session_id)
    ctx = repo.get_repository_context(session_id)
    analysis = repo.get_latest_analysis(session_id)
    artifacts = repo.list_artifacts(session_id)
    latest_artifact = artifacts[0] if artifacts else None
    traces = repo.list_agent_traces(session_id)
    messages = repo.list_chat_messages(session_id)

    repo_out: Optional[RepoContextOut] = None
    if ctx is not None:
        files = repo.get_repo_files(ctx.id, limit=200)
        repo_out = RepoContextOut(
            repo_name=ctx.repo_name,
            commit_hash=ctx.commit_hash,
            branch_name=ctx.branch_name,
            file_count=ctx.file_count,
            total_lines=ctx.total_lines,
            total_bytes=ctx.total_bytes,
            avg_debt_score=ctx.avg_debt_score,
            language_breakdown=ctx.language_breakdown,
            gemini_file_name=ctx.gemini_file_name,
            files=[
                RepoFileOut(
                    relative_path=f.relative_path,
                    filename=f.filename,
                    language=f.language,
                    line_count=f.line_count,
                    function_count=f.function_count,
                    class_count=f.class_count,
                    complexity_score=f.complexity_score,
                    docstring_coverage=f.docstring_coverage,
                    debt_score=f.debt_score,
                    metrics_json=f.metrics_json,
                )
                for f in files
            ],
        )

    analysis_out: Optional[AnalysisReportOut] = None
    if analysis is not None:
        analysis_out = AnalysisReportOut(
            id=analysis.id,
            health_score=analysis.health_score,
            target_file_path=analysis.target_file_path,
            summary_markdown=analysis.summary_markdown,
            issues_json=analysis.issues_json,
            refactoring_plan_json=analysis.refactoring_plan_json,
            model_used=analysis.model_used,
            tokens_used=analysis.tokens_used,
            latency_ms=analysis.latency_ms,
            created_at=analysis.created_at,
        )

    artifact_outs = [_serialize_artifact(a) for a in artifacts]

    return SessionDetailResponse(
        session=SessionSummaryOut(
            id=sess.id,
            title=sess.title,
            status=sess.status,
            source_type=sess.source_type,
            source_url=sess.source_url,
            created_at=sess.created_at,
            updated_at=sess.updated_at,
        ),
        repository=repo_out,
        analysis=analysis_out,
        artifact=artifact_outs[0] if artifact_outs else None,
        artifacts=artifact_outs,
        traces=[
            AgentTraceOut(
                run_id=t.run_id,
                agent_name=t.agent_name,
                step_name=t.step_name,
                status=t.status,
                model_name=t.model_name,
                output_summary=t.output_summary,
                tokens_used=t.tokens_used,
                latency_ms=t.latency_ms,
                created_at=t.created_at,
            )
            for t in traces
        ],
        history=[
            ChatMessageOut(
                role=m.role,
                content=m.content,
                tool_calls_json=m.tool_calls_json,
                retrieved_chunks_json=m.retrieved_chunks_json,
                created_at=m.created_at,
            )
            for m in messages
        ],
        file_name=ctx.gemini_file_name if ctx else None,
        generated_file=latest_artifact.output_filename if latest_artifact else None,
    )


@router.get("/api/health", response_model=HealthResponse)
def health_check(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    """Readiness probe verifying PostgreSQL connectivity and configuration."""
    repo = ContextRepository(db)
    db_status = "connected"
    try:
        repo.check_health()
    except Exception as exc:
        logger.error("Database health check failed: %s", exc)
        db_status = f"error: {exc}"
    return HealthResponse(
        status="ok" if db_status == "connected" else "degraded",
        version=settings.app_version,
        database=db_status,
        llm_provider=settings.llm_provider,
        llm_model=settings.llm_model,
        llm_configured=settings.has_active_llm_key(),
        gemini_configured=settings.has_active_llm_key(),
    )


@router.get("/api/sessions", response_model=List[SessionSummaryOut])
def list_sessions(db: Session = Depends(get_db)) -> List[SessionSummaryOut]:
    """List persisted sessions from PostgreSQL ordered by recency."""
    repo = ContextRepository(db)
    return [
        SessionSummaryOut(
            id=s.id,
            title=s.title,
            status=s.status,
            source_type=s.source_type,
            source_url=s.source_url,
            created_at=s.created_at,
            updated_at=s.updated_at,
        )
        for s in repo.list_sessions()
    ]


@router.post("/api/sessions", response_model=SessionSummaryOut)
def create_session(
    req: SessionCreateRequest,
    db: Session = Depends(get_db),
) -> SessionSummaryOut:
    """Create a new persisted workspace session."""
    sess_id = req.session_id or f"sess_{uuid.uuid4().hex[:12]}"
    try:
        validate_session_id(sess_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    repo = ContextRepository(db)
    sess = repo.get_or_create_session(sess_id, title=req.title)
    return SessionSummaryOut(
        id=sess.id,
        title=sess.title,
        status=sess.status,
        source_type=sess.source_type,
        source_url=sess.source_url,
        created_at=sess.created_at,
        updated_at=sess.updated_at,
    )


@router.patch("/api/sessions/{session_id}", response_model=SessionSummaryOut)
def rename_session(
    session_id: str,
    req: SessionRenameRequest,
    db: Session = Depends(get_db),
) -> SessionSummaryOut:
    """Rename an existing session."""
    repo = ContextRepository(db)
    sess = repo.get_session(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    updated = repo.update_session_status(session_id, sess.status, title=req.title)
    return SessionSummaryOut(
        id=updated.id,
        title=updated.title,
        status=updated.status,
        source_type=updated.source_type,
        source_url=updated.source_url,
        created_at=updated.created_at,
        updated_at=updated.updated_at,
    )


@router.delete("/api/sessions/{session_id}")
def delete_session(session_id: str, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Delete a session and all cascaded context/history rows."""
    repo = ContextRepository(db)
    deleted = repo.delete_session(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found.")
    return {"status": "deleted", "session_id": session_id}


@router.delete("/api/sessions")
def clear_sessions(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Delete all sessions from PostgreSQL."""
    repo = ContextRepository(db)
    count = repo.clear_all_sessions()
    return {"status": "cleared", "deleted_count": count}


@router.get("/api/history/{session_id}", response_model=SessionDetailResponse)
def get_history_endpoint(
    session_id: str,
    db: Session = Depends(get_db),
) -> SessionDetailResponse:
    """Hydrate complete session state from PostgreSQL."""
    try:
        validate_session_id(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo = ContextRepository(db)
    return _build_session_detail(session_id, repo)


@router.post("/api/ingest")
def ingest_endpoint(
    req: SessionActionRequest,
    db: Session = Depends(get_db),
    context_service: ContextService = Depends(get_context_service),
    llm_client: LLMClientProtocol = Depends(get_llm_client),
) -> Dict[str, Any]:
    """Clone/read repository, compute AST metrics, and store context in PostgreSQL."""
    if not req.data or not req.data.strip():
        raise HTTPException(status_code=400, detail="Repository URL or path is required.")
    repo = ContextRepository(db)
    with _session_execution_guard(req.session_id):
        try:
            ctx = context_service.ingest_repository(
                session_id=req.session_id,
                source=req.data.strip(),
                repo=repo,
                llm_client=llm_client,
            )
            return {
                "status": "success",
                "repo_name": ctx.repo_name,
                "file_name": ctx.gemini_file_name or f"db://{ctx.id}",
                "file_count": ctx.file_count,
                "total_lines": ctx.total_lines,
                "avg_debt_score": ctx.avg_debt_score,
            }
        except (ValueError, FileNotFoundError) as exc:
            repo.update_session_status(req.session_id, "failed")
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Ingestion failed for session %s", req.session_id)
            repo.update_session_status(req.session_id, "failed")
            raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/analyze")
def analyze_endpoint(
    req: SessionActionRequest,
    db: Session = Depends(get_db),
    orchestrator: RepoRangerOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Run the Analyst Agent and persist structured technical debt audit."""
    repo = ContextRepository(db)
    with _session_execution_guard(req.session_id):
        try:
            report = orchestrator.run_analysis(
                session_id=req.session_id,
                repo=repo,
                target_file_override=req.target_file,
            )
            return {
                "status": "success",
                "analysis": report.summary_markdown,
                "health_score": report.health_score,
                "target_file_path": report.target_file_path,
                "issues": report.issues_json,
                "refactoring_plan": report.refactoring_plan_json,
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Analysis failed for session %s", req.session_id)
            repo.update_session_status(req.session_id, "failed")
            raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/refactor")
def refactor_endpoint(
    req: SessionActionRequest,
    db: Session = Depends(get_db),
    orchestrator: RepoRangerOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Run Developer -> Reviewer -> Finalize LangGraph subgraph."""
    repo = ContextRepository(db)
    with _session_execution_guard(req.session_id):
        try:
            artifact = orchestrator.run_refactor_pipeline(
                session_id=req.session_id,
                repo=repo,
                target_file_override=req.target_file,
            )
            return {
                "status": "success",
                "generated_file": artifact.output_filename,
                "artifact": _serialize_artifact(artifact).model_dump(mode="json"),
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Refactor failed for session %s", req.session_id)
            repo.update_session_status(req.session_id, "failed")
            raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/pipeline/stream")
def stream_pipeline_endpoint(
    req: SessionActionRequest,
    orchestrator: RepoRangerOrchestrator = Depends(get_orchestrator),
    context_service: ContextService = Depends(get_context_service),
    llm_client: LLMClientProtocol = Depends(get_llm_client),
):
    """Stream real-time Server-Sent Events across Ingest -> Analyst -> Developer -> Reviewer."""
    if not req.data or not req.data.strip():
        raise HTTPException(status_code=400, detail="Repository URL or path is required.")

    exec_lock = _acquire_session_execution(req.session_id)
    event_queue: queue.Queue[Optional[Dict[str, Any]]] = queue.Queue()

    def emit(payload: Dict[str, Any]) -> None:
        event_queue.put(payload)

    def worker() -> None:
        db_manager = get_db_manager()
        try:
            # Phase 1: Persist repository ingestion independently so LLM errors never roll back DB context
            with db_manager.session_scope() as ingest_db:
                ingest_repo = ContextRepository(ingest_db)
                emit(
                    {
                        "event": "step",
                        "agent": "ingestor",
                        "status": "started",
                        "message": "Cloning repository, running AST static analyzer, and indexing PostgreSQL chunks...",
                    }
                )
                ctx = context_service.ingest_repository(
                    session_id=req.session_id,
                    source=req.data.strip(),
                    repo=ingest_repo,
                    llm_client=llm_client,
                )
                emit(
                    {
                        "event": "ingest_complete",
                        "agent": "ingestor",
                        "status": "completed",
                        "repo_name": ctx.repo_name,
                        "file_count": ctx.file_count,
                        "total_lines": ctx.total_lines,
                        "avg_debt_score": ctx.avg_debt_score,
                    }
                )

            # Phase 2: Run LangGraph Analyst -> Developer -> Reviewer -> Finalize workflow
            with db_manager.session_scope() as agent_db:
                agent_repo = ContextRepository(agent_db)
                orchestrator.run_full_pipeline(
                    session_id=req.session_id,
                    repo=agent_repo,
                    target_file_override=req.target_file,
                    emit_event=emit,
                )
                emit({"event": "pipeline_done", "status": "completed"})
        except Exception as exc:
            logger.exception("Streaming pipeline error for session %s", req.session_id)
            try:
                with db_manager.session_scope() as err_db:
                    ContextRepository(err_db).update_session_status(req.session_id, "failed")
            except Exception:
                pass
            emit({"event": "error", "message": str(exc)})
        finally:
            exec_lock.release()
            event_queue.put(None)

    try:
        threading.Thread(target=worker, daemon=True).start()
    except Exception:
        exec_lock.release()
        raise

    def event_generator():
        while True:
            item = event_queue.get()
            if item is None:
                break
            yield f"data: {json.dumps(item)}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get("/api/search/{session_id}")
def search_context_endpoint(
    session_id: str,
    q: str = Query(default="", max_length=300),
    limit: int = Query(default=8, ge=1, le=25),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Query indexed repository code chunks using PostgreSQL Full-Text Search."""
    repo = ContextRepository(db)
    chunks = repo.search_code_chunks(session_id, q, limit=limit)
    return {
        "query": q,
        "count": len(chunks),
        "results": [
            {
                "relative_path": c.relative_path,
                "symbol_name": c.symbol_name,
                "start_line": c.start_line,
                "end_line": c.end_line,
                "token_estimate": c.token_estimate,
                "content": c.content,
            }
            for c in chunks
        ],
    }


@router.post("/api/chat")
def chat_endpoint(
    req: SessionActionRequest,
    db: Session = Depends(get_db),
    chat_agent: ChatAgent = Depends(get_chat_agent),
) -> Dict[str, Any]:
    """Handle multi-turn context-aware chat backed by PostgreSQL history and FTS."""
    if not req.data or not req.data.strip():
        raise HTTPException(status_code=400, detail="Chat message cannot be empty.")
    repo = ContextRepository(db)
    try:
        turn = chat_agent.handle_message(
            session_id=req.session_id,
            user_message=req.data,
            repo=repo,
        )
        return {
            "reply": turn.reply,
            "retrieved_chunks": turn.retrieved_chunks,
            "tool_calls": turn.tool_calls,
            "generated_file": turn.generated_file,
        }
    except Exception as exc:
        logger.exception("Chat error for session %s", req.session_id)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/download/{filename}")
def download_file(
    filename: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    """Download refactored file from disk or fall back to PostgreSQL artifact store."""
    try:
        disk_path = safe_resolve_within(settings.output_dir, filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if disk_path.exists() and disk_path.is_file():
        return FileResponse(disk_path, filename=disk_path.name)

    stmt = (
        select(RefactorArtifact)
        .where(RefactorArtifact.output_filename == disk_path.name)
        .order_by(RefactorArtifact.created_at.desc())
        .limit(1)
    )
    artifact = db.scalar(stmt)
    if artifact is not None:
        return Response(
            content=artifact.refactored_content,
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{artifact.output_filename}"'
            },
        )
    raise HTTPException(status_code=404, detail="Artifact file not found.")


@router.get("/api/artifacts/{artifact_id}/download")
def download_artifact_by_id(
    artifact_id: str,
    db: Session = Depends(get_db),
):
    """Download a specific versioned refactored artifact directly from PostgreSQL."""
    artifact = db.get(RefactorArtifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found.")
    return Response(
        content=artifact.refactored_content,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{artifact.output_filename}"'
        },
    )
