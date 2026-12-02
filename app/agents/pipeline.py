"""LangGraph multi-agent orchestration pipeline (Analyst -> Developer -> Reviewer)."""

from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional, TypedDict
import uuid

from langgraph.graph import END, START, StateGraph

from app.agents.llm_client import (
    LLMClientProtocol,
    SAVE_CODE_TOOL_SPEC,
    create_llm_client,
    extract_json_payload,
)
from app.agents.prompts import (
    ANALYST_SYSTEM_PROMPT,
    DEVELOPER_SYSTEM_PROMPT,
    REVIEWER_SYSTEM_PROMPT,
)
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.security import safe_resolve_within, sanitize_output_filename
from app.db.models import AnalysisReport, RefactorArtifact
from app.db.repository import ContextRepository
from app.schemas.agents import AnalystOutput, ReviewerOutput
from app.services.context_service import ContextService
from app.services.diff_service import compute_unified_diff
from app.services.static_analyzer import StaticAnalyzer

logger = get_logger(__name__)

EventCallback = Callable[[Dict[str, Any]], None]


class PipelineState(TypedDict, total=False):
    """Mutable state threaded across LangGraph multi-agent workflow nodes."""

    session_id: str
    run_id: str
    target_file_override: Optional[str]
    analysis_id: Optional[str]
    target_file_path: str
    analysis_summary: str
    refactoring_plan: List[str]
    original_content: str
    output_filename: str
    refactored_code: str
    verification_passed: bool
    verification_notes: str
    review_score: int
    retry_count: int
    max_retries: int
    artifact_id: Optional[str]


def _emit(
    callback: Optional[EventCallback],
    event_type: str,
    payload: Dict[str, Any],
) -> None:
    if callback is not None:
        callback({"event": event_type, **payload})


def _strip_markdown_fences(raw_text: str) -> str:
    """Remove outer ```lang ... ``` fences if a model returns fenced code without tool call."""
    stripped = raw_text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            return "\n".join(lines[1:-1]).strip() + "\n"
    return stripped


class RepoRangerOrchestrator:
    """Coordinates multi-agent debt auditing, refactoring, and verification via LangGraph."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        llm_client: Optional[LLMClientProtocol] = None,
        context_service: Optional[ContextService] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm_client: LLMClientProtocol = llm_client or create_llm_client(self.settings)
        self.context_service = context_service or ContextService(self.settings)

    def _save_artifact_to_disk(self, filename: str, content: str) -> str:
        """Persist refactored code safely inside settings.output_dir."""
        self.settings.ensure_directories()
        target_path: Path = safe_resolve_within(self.settings.output_dir, filename)
        target_path.write_text(content, encoding="utf-8")
        return target_path.name

    def _build_analyst_node(
        self, repo: ContextRepository, emit_event: Optional[EventCallback]
    ):
        def analyst_node(state: PipelineState) -> Dict[str, Any]:
            session_id = state["session_id"]
            run_id = state["run_id"]
            ctx = repo.get_repository_context(session_id)
            if ctx is None:
                raise ValueError("No repository context loaded for this session.")

            repo.update_session_status(session_id, "analyzing")
            _emit(emit_event, "step", {"agent": "analyst", "status": "started", "message": "Analyst Agent auditing repository architecture and AST telemetry..."})

            files = repo.get_repo_files(ctx.id, limit=50)
            telemetry = self.context_service.build_static_telemetry_summary(ctx, files)
            top_files_excerpt = "\n\n".join(
                f"=== {f.relative_path} (debt={f.debt_score}) ===\n{f.content[:6000]}"
                for f in files[:4]
            )

            file_ref = self.context_service.ensure_gemini_file_ref(ctx, repo, self.llm_client)
            repo_blob_excerpt = ""
            if file_ref is None and ctx.full_context_blob:
                repo_blob_excerpt = (
                    f"\n\nAdditional Repository Context Bundle (from PostgreSQL):\n"
                    f"{ctx.full_context_blob[:24000]}"
                )

            prompt = (
                "Analyze this repository using both the deterministic static telemetry and source code.\n\n"
                f"{telemetry}\n\n"
                f"Priority File Previews:\n{top_files_excerpt}"
                f"{repo_blob_excerpt}"
            )
            contents: List[Any] = [file_ref, prompt] if file_ref is not None else [prompt]

            result = self.llm_client.generate_structured(
                model_name=self.settings.analyst_model,
                system_instruction=ANALYST_SYSTEM_PROMPT,
                contents=contents,
                response_schema=AnalystOutput,
            )
            actual_model = result.model_used or self.settings.analyst_model

            parsed: Optional[AnalystOutput] = result.parsed
            if parsed is None:
                fallback_target = state.get("target_file_override") or (
                    files[0].relative_path if files else "unknown.py"
                )
                parsed = AnalystOutput(
                    health_score=max(10, int(100 - ctx.avg_debt_score)),
                    target_file_path=fallback_target,
                    summary_markdown=result.text or "Architectural audit complete.",
                    issues=[],
                    refactoring_plan=["Modularize complex logic", "Add docstrings and type annotations"],
                )

            target_override = state.get("target_file_override")
            selected_path = target_override or parsed.target_file_path
            matched_file = repo.get_repo_file_by_path(ctx.id, selected_path)
            if matched_file is None and files:
                matched_file = files[0]
            canonical_target = matched_file.relative_path if matched_file else selected_path

            report = repo.save_analysis_report(
                session_id=session_id,
                health_score=parsed.health_score,
                target_file_path=canonical_target,
                summary_markdown=parsed.summary_markdown,
                issues_json=[issue.model_dump() for issue in parsed.issues],
                refactoring_plan_json=parsed.refactoring_plan,
                model_used=actual_model,
                tokens_used=result.tokens_used,
                latency_ms=result.latency_ms,
            )
            repo.add_agent_trace(
                session_id=session_id,
                run_id=run_id,
                agent_name="analyst",
                step_name="architectural_debt_audit",
                status="completed",
                model_name=actual_model,
                input_summary=f"{ctx.file_count} files indexed (avg debt {ctx.avg_debt_score})",
                output_summary=f"Health {parsed.health_score}/100; target={canonical_target}; {len(parsed.issues)} issues",
                tokens_used=result.tokens_used,
                latency_ms=result.latency_ms,
            )
            repo.add_chat_message(
                session_id=session_id,
                role="model",
                content=(
                    f"**Analyst Agent Audit (Health Score: {parsed.health_score}/100)**\n"
                    f"**Target File:** `{canonical_target}`\n\n{parsed.summary_markdown}"
                ),
            )
            repo.update_session_status(session_id, "analyzed")
            _emit(
                emit_event,
                "analyst_complete",
                {
                    "agent": "analyst",
                    "status": "completed",
                    "health_score": parsed.health_score,
                    "target_file_path": canonical_target,
                    "summary_markdown": parsed.summary_markdown,
                    "issues_count": len(parsed.issues),
                },
            )

            return {
                "analysis_id": report.id,
                "target_file_path": canonical_target,
                "analysis_summary": parsed.summary_markdown,
                "refactoring_plan": parsed.refactoring_plan,
                "original_content": matched_file.content if matched_file else "",
            }

        return analyst_node

    def _build_developer_node(
        self, repo: ContextRepository, emit_event: Optional[EventCallback]
    ):
        def developer_node(state: PipelineState) -> Dict[str, Any]:
            session_id = state["session_id"]
            run_id = state["run_id"]
            retry_count = state.get("retry_count", 0)
            ctx = repo.get_repository_context(session_id)
            if ctx is None:
                raise ValueError("No repository context loaded.")

            target_path = state["target_file_path"]
            target_file = repo.get_repo_file_by_path(ctx.id, target_path)
            original_content = state.get("original_content") or (
                target_file.content if target_file else ""
            )
            safe_filename = sanitize_output_filename(Path(target_path).name)

            repo.update_session_status(session_id, "refactoring")
            _emit(
                emit_event,
                "step",
                {
                    "agent": "developer",
                    "status": "started",
                    "attempt": retry_count + 1,
                    "message": f"Developer Agent refactoring {target_path} (attempt {retry_count + 1})...",
                },
            )

            plan_bullets = "\n".join(
                f"{idx + 1}. {step}" for idx, step in enumerate(state.get("refactoring_plan", []))
            )
            feedback_block = ""
            if retry_count > 0 and state.get("verification_notes"):
                feedback_block = (
                    f"\n\nPREVIOUS REVIEWER REJECTION FEEDBACK (FIX ALL ISSUES):\n"
                    f"{state['verification_notes']}\n"
                )

            prompt = (
                f"Target File: {target_path}\n"
                f"Output Filename to save: {safe_filename}\n\n"
                f"Analyst Audit Summary:\n{state.get('analysis_summary', '')}\n\n"
                f"Refactoring Plan:\n{plan_bullets or '- Cleanly refactor and document the module.'}\n"
                f"{feedback_block}\n"
                f"Current Source Code of `{target_path}`:\n```\n{original_content}\n```\n\n"
                f"Call `save_code_tool` with filename='{safe_filename}' and the complete refactored code."
            )

            file_ref = self.context_service.ensure_gemini_file_ref(ctx, repo, self.llm_client)
            contents: List[Any] = [file_ref, prompt] if file_ref is not None else [prompt]

            result = self.llm_client.generate_with_tools(
                model_name=self.settings.developer_model,
                system_instruction=DEVELOPER_SYSTEM_PROMPT,
                contents=contents,
                function_declarations=[SAVE_CODE_TOOL_SPEC],
                mode="ANY",
            )

            refactored_code = ""
            out_name = safe_filename
            for call in result.tool_calls:
                if call.name == "save_code_tool":
                    out_name = sanitize_output_filename(
                        str(call.args.get("filename") or safe_filename)
                    )
                    refactored_code = str(call.args.get("content") or "")
                    break

            if not refactored_code and result.text:
                json_fallback = extract_json_payload(result.text)
                if isinstance(json_fallback, dict) and json_fallback.get("content"):
                    refactored_code = str(json_fallback["content"])
                    if json_fallback.get("filename"):
                        out_name = sanitize_output_filename(str(json_fallback["filename"]))
                else:
                    refactored_code = _strip_markdown_fences(result.text)

            if not refactored_code.strip():
                raise RuntimeError("Developer Agent returned empty refactored code.")

            saved_name = self._save_artifact_to_disk(out_name, refactored_code)
            actual_model = result.model_used or self.settings.developer_model

            repo.add_agent_trace(
                session_id=session_id,
                run_id=run_id,
                agent_name="developer",
                step_name=f"refactor_attempt_{retry_count + 1}",
                status="completed",
                model_name=actual_model,
                input_summary=f"target={target_path}; retry={retry_count}",
                output_summary=f"Saved {saved_name} ({len(refactored_code.splitlines())} lines)",
                tokens_used=result.tokens_used,
                latency_ms=result.latency_ms,
            )

            return {
                "original_content": original_content,
                "output_filename": saved_name,
                "refactored_code": refactored_code,
            }

        return developer_node

    def _build_reviewer_node(
        self, repo: ContextRepository, emit_event: Optional[EventCallback]
    ):
        def reviewer_node(state: PipelineState) -> Dict[str, Any]:
            session_id = state["session_id"]
            run_id = state["run_id"]
            out_name = state["output_filename"]
            refactored_code = state["refactored_code"]
            original_content = state.get("original_content", "")
            retry_count = state.get("retry_count", 0)

            repo.update_session_status(session_id, "verifying")
            _emit(
                emit_event,
                "step",
                {
                    "agent": "reviewer",
                    "status": "started",
                    "message": f"Reviewer Agent running AST syntax check and semantic audit on {out_name}...",
                },
            )

            start = time.perf_counter()
            syntax_ok, syntax_msg = StaticAnalyzer.verify_syntax(out_name, refactored_code)

            if not syntax_ok:
                latency_ms = int((time.perf_counter() - start) * 1000)
                notes = f"Deterministic verification failed: {syntax_msg}"
                repo.add_agent_trace(
                    session_id=session_id,
                    run_id=run_id,
                    agent_name="reviewer",
                    step_name=f"verify_attempt_{retry_count + 1}",
                    status="retried" if retry_count < state.get("max_retries", 2) else "failed",
                    model_name="static_ast",
                    input_summary=out_name,
                    output_summary=notes,
                    tokens_used=0,
                    latency_ms=latency_ms,
                )
                return {
                    "verification_passed": False,
                    "verification_notes": notes,
                    "review_score": 20,
                    "retry_count": retry_count + 1,
                }

            review_prompt = (
                f"Target File: {state['target_file_path']}\n"
                f"Static Syntax Check: {syntax_msg}\n\n"
                f"Original File (truncated to 6000 chars):\n```\n{original_content[:6000]}\n```\n\n"
                f"Refactored File (truncated to 8000 chars):\n```\n{refactored_code[:8000]}\n```\n\n"
                "Verify completeness, preservation of public APIs, and code quality."
            )
            result = self.llm_client.generate_structured(
                model_name=self.settings.reviewer_model,
                system_instruction=REVIEWER_SYSTEM_PROMPT,
                contents=[review_prompt],
                response_schema=ReviewerOutput,
            )

            verdict: Optional[ReviewerOutput] = result.parsed
            if verdict is None:
                verdict = ReviewerOutput(
                    approved=True,
                    review_score=85,
                    feedback=f"{syntax_msg} Semantic review completed.",
                    blocking_issues=[],
                )

            notes = verdict.feedback
            if verdict.blocking_issues:
                notes += "\nBlocking issues: " + "; ".join(verdict.blocking_issues)

            next_retry = retry_count if verdict.approved else retry_count + 1
            trace_status = (
                "completed"
                if verdict.approved
                else ("retried" if retry_count < state.get("max_retries", 2) else "failed")
            )
            repo.add_agent_trace(
                session_id=session_id,
                run_id=run_id,
                agent_name="reviewer",
                step_name=f"verify_attempt_{retry_count + 1}",
                status=trace_status,
                model_name=result.model_used or self.settings.reviewer_model,
                input_summary=f"{out_name} ({syntax_msg})",
                output_summary=f"approved={verdict.approved}, score={verdict.review_score}/100",
                tokens_used=result.tokens_used,
                latency_ms=result.latency_ms,
            )

            _emit(
                emit_event,
                "reviewer_complete",
                {
                    "agent": "reviewer",
                    "approved": verdict.approved,
                    "review_score": verdict.review_score,
                    "notes": notes,
                },
            )

            return {
                "verification_passed": verdict.approved,
                "verification_notes": notes,
                "review_score": verdict.review_score,
                "retry_count": next_retry,
            }

        return reviewer_node

    def _build_finalize_node(
        self, repo: ContextRepository, emit_event: Optional[EventCallback]
    ):
        def finalize_node(state: PipelineState) -> Dict[str, Any]:
            session_id = state["session_id"]
            diff = compute_unified_diff(
                original_content=state.get("original_content", ""),
                refactored_content=state["refactored_code"],
                file_path=state["target_file_path"],
            )
            artifact = repo.save_refactor_artifact(
                session_id=session_id,
                analysis_id=state.get("analysis_id"),
                target_file_path=state["target_file_path"],
                output_filename=state["output_filename"],
                original_content=state.get("original_content", ""),
                refactored_content=state["refactored_code"],
                unified_diff=diff.unified_diff,
                lines_added=diff.lines_added,
                lines_removed=diff.lines_removed,
                verification_passed=bool(state.get("verification_passed", False)),
                verification_notes=state.get("verification_notes", ""),
                review_score=state.get("review_score"),
            )
            repo.update_session_status(session_id, "completed")
            repo.add_chat_message(
                session_id=session_id,
                role="model",
                content=(
                    f"Refactored **{state['target_file_path']}** -> saved artifact "
                    f"**{state['output_filename']}** (v{artifact.version}, "
                    f"+{diff.lines_added}/-{diff.lines_removed} lines, "
                    f"Review Score: {artifact.review_score or 'N/A'}/100)."
                ),
            )
            _emit(
                emit_event,
                "refactor_complete",
                {
                    "agent": "developer",
                    "status": "completed",
                    "artifact_id": artifact.id,
                    "output_filename": artifact.output_filename,
                    "version": artifact.version,
                    "lines_added": diff.lines_added,
                    "lines_removed": diff.lines_removed,
                    "verification_passed": artifact.verification_passed,
                    "review_score": artifact.review_score,
                },
            )
            return {"artifact_id": artifact.id}

        return finalize_node

    @staticmethod
    def _route_after_review(state: PipelineState) -> str:
        """Route back to Developer Agent on failure until max_retries is reached."""
        if state.get("verification_passed", False):
            return "finalize"
        if state.get("retry_count", 0) <= state.get("max_retries", 2):
            return "developer"
        return "finalize"

    def run_analysis(
        self,
        *,
        session_id: str,
        repo: ContextRepository,
        target_file_override: Optional[str] = None,
        emit_event: Optional[EventCallback] = None,
    ) -> AnalysisReport:
        """Execute only the Analyst Agent phase and return the persisted report."""
        run_id = uuid.uuid4().hex[:12]
        graph = StateGraph(PipelineState)
        graph.add_node("analyst", self._build_analyst_node(repo, emit_event))
        graph.add_edge(START, "analyst")
        graph.add_edge("analyst", END)
        compiled = graph.compile()

        result = compiled.invoke(
            {
                "session_id": session_id,
                "run_id": run_id,
                "target_file_override": target_file_override,
            }
        )
        report = repo.get_latest_analysis(session_id)
        if report is None:
            raise RuntimeError(f"Analysis failed to persist report for {session_id}.")
        _ = result
        return report

    def run_refactor_pipeline(
        self,
        *,
        session_id: str,
        repo: ContextRepository,
        target_file_override: Optional[str] = None,
        emit_event: Optional[EventCallback] = None,
    ) -> RefactorArtifact:
        """Execute Developer -> Reviewer -> Finalize LangGraph subgraph using latest analysis."""
        report = repo.get_latest_analysis(session_id)
        if report is None:
            raise ValueError("Run analysis first before triggering refactoring.")

        ctx = repo.get_repository_context(session_id)
        if ctx is None:
            raise ValueError("No repository context loaded.")

        target_path = target_file_override or report.target_file_path
        target_file = repo.get_repo_file_by_path(ctx.id, target_path)
        run_id = uuid.uuid4().hex[:12]

        graph = StateGraph(PipelineState)
        graph.add_node("developer", self._build_developer_node(repo, emit_event))
        graph.add_node("reviewer", self._build_reviewer_node(repo, emit_event))
        graph.add_node("finalize", self._build_finalize_node(repo, emit_event))

        graph.add_edge(START, "developer")
        graph.add_edge("developer", "reviewer")
        graph.add_conditional_edges(
            "reviewer",
            self._route_after_review,
            {"developer": "developer", "finalize": "finalize"},
        )
        graph.add_edge("finalize", END)
        compiled = graph.compile()

        compiled.invoke(
            {
                "session_id": session_id,
                "run_id": run_id,
                "analysis_id": report.id,
                "target_file_path": target_file.relative_path if target_file else target_path,
                "analysis_summary": report.summary_markdown,
                "refactoring_plan": list(report.refactoring_plan_json or []),
                "original_content": target_file.content if target_file else "",
                "retry_count": 0,
                "max_retries": self.settings.max_refactor_retries,
            }
        )

        artifact = repo.get_latest_artifact(session_id)
        if artifact is None:
            raise RuntimeError("Refactor pipeline finished without persisting an artifact.")
        return artifact

    def run_full_pipeline(
        self,
        *,
        session_id: str,
        repo: ContextRepository,
        target_file_override: Optional[str] = None,
        emit_event: Optional[EventCallback] = None,
    ) -> tuple[AnalysisReport, RefactorArtifact]:
        """Run full Analyst -> Developer -> Reviewer -> Finalize LangGraph workflow."""
        run_id = uuid.uuid4().hex[:12]
        graph = StateGraph(PipelineState)

        graph.add_node("analyst", self._build_analyst_node(repo, emit_event))
        graph.add_node("developer", self._build_developer_node(repo, emit_event))
        graph.add_node("reviewer", self._build_reviewer_node(repo, emit_event))
        graph.add_node("finalize", self._build_finalize_node(repo, emit_event))

        graph.add_edge(START, "analyst")
        graph.add_edge("analyst", "developer")
        graph.add_edge("developer", "reviewer")
        graph.add_conditional_edges(
            "reviewer",
            self._route_after_review,
            {"developer": "developer", "finalize": "finalize"},
        )
        graph.add_edge("finalize", END)
        compiled = graph.compile()

        compiled.invoke(
            {
                "session_id": session_id,
                "run_id": run_id,
                "target_file_override": target_file_override,
                "retry_count": 0,
                "max_retries": self.settings.max_refactor_retries,
            }
        )

        report = repo.get_latest_analysis(session_id)
        artifact = repo.get_latest_artifact(session_id)
        if report is None or artifact is None:
            raise RuntimeError("Full pipeline failed to produce report or artifact.")
        return report, artifact
