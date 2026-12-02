"""Context-aware conversational agent backed by PostgreSQL FTS chunk retrieval."""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import uuid

from app.agents.llm_client import (
    LLMClientProtocol,
    SAVE_CODE_TOOL_SPEC,
    create_llm_client,
)
from app.agents.prompts import CHAT_SYSTEM_PROMPT
from app.core.config import Settings, get_settings
from app.core.security import safe_resolve_within, sanitize_output_filename
from app.db.repository import ContextRepository
from app.services.context_service import ContextService
from app.services.diff_service import compute_unified_diff
from app.services.static_analyzer import StaticAnalyzer


@dataclass
class ChatTurnResult:
    """Result returned after persisting and executing a chat turn."""

    reply: str
    retrieved_chunks: List[Dict[str, Any]] = field(default_factory=list)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    generated_file: Optional[str] = None


class ChatAgent:
    """Conversational assistant injecting PostgreSQL audit, diffs, and FTS code chunks."""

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

    def handle_message(
        self,
        *,
        session_id: str,
        user_message: str,
        repo: ContextRepository,
    ) -> ChatTurnResult:
        """Persist user query, retrieve DB context + FTS chunks, invoke LLM, and save reply."""
        cleaned_msg = user_message.strip()
        if not cleaned_msg:
            raise ValueError("Chat message cannot be empty.")

        repo.add_chat_message(session_id=session_id, role="user", content=cleaned_msg)

        ctx = repo.get_repository_context(session_id)
        analysis = repo.get_latest_analysis(session_id)
        latest_artifact = repo.get_latest_artifact(session_id)
        recent_history = repo.list_chat_messages(session_id, limit=25)
        matched_chunks = repo.search_code_chunks(session_id, cleaned_msg, limit=5)

        retrieved_citations: List[Dict[str, Any]] = [
            {
                "file": ch.relative_path,
                "symbol": ch.symbol_name,
                "lines": f"{ch.start_line}-{ch.end_line}",
            }
            for ch in matched_chunks
        ]

        prompt_sections: List[str] = []
        if ctx is not None:
            files = repo.get_repo_files(ctx.id, limit=15)
            prompt_sections.append(
                "--- REPOSITORY OVERVIEW ---\n"
                + self.context_service.build_static_telemetry_summary(ctx, files, top_n=8)
            )

        if analysis is not None:
            prompt_sections.append(
                f"--- LATEST TECHNICAL DEBT AUDIT (Health {analysis.health_score}/100) ---\n"
                f"Target File: {analysis.target_file_path}\n"
                f"{analysis.summary_markdown}"
            )

        if latest_artifact is not None:
            prompt_sections.append(
                f"--- LATEST REFACTOR ARTIFACT (v{latest_artifact.version}) ---\n"
                f"Output File: {latest_artifact.output_filename} | "
                f"Verification Passed: {latest_artifact.verification_passed}\n"
                f"Diff Preview:\n{latest_artifact.unified_diff[:3000]}"
            )

        if matched_chunks:
            chunk_texts = "\n\n".join(
                f"[{ch.relative_path}:{ch.start_line}-{ch.end_line}"
                f"{' (' + ch.symbol_name + ')' if ch.symbol_name else ''}]\n"
                f"{ch.content}"
                for ch in matched_chunks
            )
            prompt_sections.append(f"--- RETRIEVED CODE CHUNKS (DB FTS) ---\n{chunk_texts}")

        history_lines = [
            f"{m.role.upper()}: {m.content}"
            for m in recent_history[-16:]
            if m.role != "system"
        ]
        prompt_sections.append("--- CONVERSATION HISTORY ---\n" + "\n".join(history_lines))
        prompt_sections.append(f"USER: {cleaned_msg}\nASSISTANT:")

        full_prompt = "\n\n".join(prompt_sections)
        contents: List[Any] = [full_prompt]
        if ctx is not None:
            file_ref = self.context_service.ensure_gemini_file_ref(ctx, repo, self.llm_client)
            if file_ref is not None:
                contents.insert(0, file_ref)

        llm_result = self.llm_client.generate_with_tools(
            model_name=self.settings.chat_model,
            system_instruction=CHAT_SYSTEM_PROMPT,
            contents=contents,
            function_declarations=[SAVE_CODE_TOOL_SPEC],
            mode="AUTO",
        )

        reply_text = llm_result.text or ""
        recorded_tools: List[Dict[str, Any]] = []
        generated_file: Optional[str] = None

        for call in llm_result.tool_calls:
            if call.name == "save_code_tool":
                safe_name = sanitize_output_filename(
                    str(call.args.get("filename") or "refactored_output.py")
                )
                code_body = str(call.args.get("content") or "")
                self.settings.ensure_directories()
                target_disk = safe_resolve_within(self.settings.output_dir, safe_name)
                target_disk.write_text(code_body, encoding="utf-8")

                orig_content = ""
                orig_path = safe_name
                if ctx is not None:
                    matched_file = repo.get_repo_file_by_path(ctx.id, safe_name)
                    if matched_file is not None:
                        orig_content = matched_file.content
                        orig_path = matched_file.relative_path

                diff = compute_unified_diff(orig_content, code_body, orig_path)
                syntax_ok, syntax_msg = StaticAnalyzer.verify_syntax(safe_name, code_body)
                repo.save_refactor_artifact(
                    session_id=session_id,
                    analysis_id=analysis.id if analysis else None,
                    target_file_path=orig_path,
                    output_filename=safe_name,
                    original_content=orig_content,
                    refactored_content=code_body,
                    unified_diff=diff.unified_diff,
                    lines_added=diff.lines_added,
                    lines_removed=diff.lines_removed,
                    verification_passed=syntax_ok,
                    verification_notes=syntax_msg,
                    review_score=90 if syntax_ok else 40,
                )
                generated_file = safe_name
                recorded_tools.append({"name": call.name, "filename": safe_name})
                reply_text += f"\n\n⚡ Saved updated code to **{safe_name}** (+{diff.lines_added}/-{diff.lines_removed} lines)."

        if not reply_text.strip():
            reply_text = "Completed your request."

        repo.add_chat_message(
            session_id=session_id,
            role="model",
            content=reply_text,
            tool_calls_json=recorded_tools or None,
            retrieved_chunks_json=retrieved_citations or None,
        )
        repo.add_agent_trace(
            session_id=session_id,
            run_id=uuid.uuid4().hex[:12],
            agent_name="chat",
            step_name="rag_chat_turn",
            status="completed",
            model_name=llm_result.model_used or self.settings.chat_model,
            input_summary=cleaned_msg[:120],
            output_summary=f"citations={len(retrieved_citations)}, tools={len(recorded_tools)}",
            tokens_used=llm_result.tokens_used,
            latency_ms=llm_result.latency_ms,
        )

        return ChatTurnResult(
            reply=reply_text,
            retrieved_chunks=retrieved_citations,
            tool_calls=recorded_tools,
            generated_file=generated_file,
        )
