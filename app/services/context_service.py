"""Repository indexing, chunking, PostgreSQL persistence, and Gemini File hydration."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.models import RepoFile, RepositoryContext
from app.db.repository import ContextRepository
from app.services.git_service import GitService, cleanup_clone_dir
from app.services.static_analyzer import StaticAnalyzer

logger = get_logger(__name__)


def _chunk_file_lines(
    relative_path: str,
    extension: str,
    content: str,
    max_lines: int,
    overlap_lines: int,
) -> List[Dict[str, Any]]:
    """Split file content into overlapping line windows with optional Python symbol tags."""
    lines = content.splitlines()
    if not lines:
        return []

    symbol_map = (
        StaticAnalyzer.extract_python_symbol_map(content)
        if extension.lower() == ".py"
        else {}
    )

    chunks: List[Dict[str, Any]] = []
    step = max(1, max_lines - overlap_lines)
    idx = 0
    chunk_num = 0

    while idx < len(lines):
        window = lines[idx : idx + max_lines]
        start_line = idx + 1
        end_line = idx + len(window)
        chunk_text = "\n".join(window)

        # Determine dominant symbol in this window
        symbol_name: Optional[str] = None
        for ln in range(start_line, end_line + 1):
            if ln in symbol_map:
                symbol_name = symbol_map[ln]
                break

        chunks.append(
            {
                "relative_path": relative_path,
                "chunk_index": chunk_num,
                "symbol_name": symbol_name,
                "start_line": start_line,
                "end_line": end_line,
                "content": chunk_text,
                "token_estimate": max(1, len(chunk_text) // 4),
            }
        )
        chunk_num += 1
        if end_line >= len(lines):
            break
        idx += step

    return chunks


class ContextService:
    """Indexes repositories into PostgreSQL and manages Gemini File API caching."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        git_service: Optional[GitService] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.git_service = git_service or GitService(self.settings)

    def ingest_repository(
        self,
        *,
        session_id: str,
        source: str,
        repo: ContextRepository,
        llm_client: Optional[Any] = None,
    ) -> RepositoryContext:
        """Clone/read repo, compute AST metrics, persist to DB, and sync Gemini file cache."""
        self.settings.ensure_directories()
        repo.update_session_status(session_id, "ingesting")

        resolved = self.git_service.resolve_source(source, session_id)
        try:
            files_payload: List[Dict[str, Any]] = []
            chunks_payload: List[Dict[str, Any]] = []
            lang_counts: Counter[str] = Counter()
            blob_parts: List[str] = []
            total_bytes = 0
            total_lines = 0

            for root, dirs, files in os.walk(resolved.root_path):
                dirs[:] = sorted(
                    d for d in dirs if d not in self.settings.ignore_dirs
                )
                for filename in sorted(files):
                    ext = Path(filename).suffix.lower()
                    if ext not in self.settings.allowed_extensions:
                        continue

                    full_path = Path(root) / filename
                    try:
                        raw_bytes = full_path.stat().st_size
                        if raw_bytes > self.settings.max_file_bytes:
                            continue
                        content = full_path.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue

                    rel_path = (
                        full_path.relative_to(resolved.root_path).as_posix()
                    )
                    file_metrics = StaticAnalyzer.analyze_file(rel_path, ext, content)
                    sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()

                    chunk_block = (
                        f"\n\n--- FILE: {rel_path} ---\n"
                        f"{content}\n"
                        f"--- END FILE: {rel_path} ---\n"
                    )
                    if total_bytes + len(chunk_block.encode("utf-8")) <= self.settings.max_context_bytes:
                        blob_parts.append(chunk_block)
                        total_bytes += len(chunk_block.encode("utf-8"))

                    total_lines += file_metrics.line_count
                    lang_counts[file_metrics.language] += 1

                    files_payload.append(
                        {
                            "relative_path": rel_path,
                            "filename": filename,
                            "extension": ext,
                            "language": file_metrics.language,
                            "sha256_hash": sha256,
                            "size_bytes": len(content.encode("utf-8")),
                            "line_count": file_metrics.line_count,
                            "function_count": file_metrics.function_count,
                            "class_count": file_metrics.class_count,
                            "complexity_score": file_metrics.complexity_score,
                            "docstring_coverage": file_metrics.docstring_coverage,
                            "debt_score": file_metrics.debt_score,
                            "metrics_json": file_metrics.metrics_json,
                            "content": content,
                        }
                    )

                    chunks_payload.extend(
                        _chunk_file_lines(
                            relative_path=rel_path,
                            extension=ext,
                            content=content,
                            max_lines=self.settings.chunk_max_lines,
                            overlap_lines=self.settings.chunk_overlap_lines,
                        )
                    )

            if not files_payload:
                raise ValueError(
                    "No supported source files found in the target repository."
                )

            full_context_blob = "".join(blob_parts)
            avg_debt = round(
                sum(f["debt_score"] for f in files_payload) / len(files_payload), 1
            )

            gemini_file_name: Optional[str] = None
            gemini_expires_at: Optional[datetime] = None
            if (
                llm_client is not None
                and llm_client.is_configured()
                and llm_client.supports_files_api()
            ):
                gemini_file_name, gemini_expires_at = self._upload_context_blob(
                    session_id=session_id,
                    blob=full_context_blob,
                    llm_client=llm_client,
                )

            ctx = repo.save_repository_context(
                session_id=session_id,
                repo_name=resolved.repo_name,
                commit_hash=resolved.commit_hash,
                branch_name=resolved.branch_name,
                file_count=len(files_payload),
                total_lines=total_lines,
                total_bytes=total_bytes,
                avg_debt_score=avg_debt,
                language_breakdown=dict(lang_counts),
                full_context_blob=full_context_blob,
                gemini_file_name=gemini_file_name,
                gemini_file_expires_at=gemini_expires_at,
                files_payload=files_payload,
                chunks_payload=chunks_payload,
            )
            repo.update_session_status(
                session_id,
                "ingested",
                title=resolved.repo_name,
                source_type=resolved.source_type,
                source_url=resolved.source_url,
            )
            repo.add_chat_message(
                session_id=session_id,
                role="system",
                content=(
                    f"Indexed **{resolved.repo_name}** ({len(files_payload)} files, "
                    f"{total_lines:,} lines, {len(chunks_payload)} searchable chunks, "
                    f"avg debt score {avg_debt}/100) into PostgreSQL context store."
                ),
            )
            return ctx
        finally:
            if resolved.should_cleanup:
                cleanup_clone_dir(resolved.root_path)

    def _upload_context_blob(
        self, session_id: str, blob: str, llm_client: Any
    ) -> tuple[Optional[str], Optional[datetime]]:
        """Write temporary context bundle and upload to Gemini Files API."""
        self.settings.ensure_directories()
        bundle_path = self.settings.context_cache_dir / f"ctx_{session_id}.txt"
        try:
            bundle_path.write_text(blob, encoding="utf-8")
            uploaded_name = llm_client.upload_context_file(
                file_path=bundle_path,
                display_name=f"RepoRanger_{session_id}",
            )
            expires_at = datetime.now(timezone.utc) + timedelta(hours=47)
            return uploaded_name, expires_at
        except Exception as exc:
            logger.warning(
                "Gemini File upload skipped/failed for session %s (DB context still intact): %s",
                session_id,
                exc,
            )
            return None, None
        finally:
            if bundle_path.exists():
                try:
                    bundle_path.unlink()
                except OSError:
                    pass

    def ensure_gemini_file_ref(
        self,
        ctx: RepositoryContext,
        repo: ContextRepository,
        llm_client: Any,
    ) -> Optional[Any]:
        """Return valid Gemini file handle, re-uploading from PostgreSQL blob if expired."""
        if not llm_client.is_configured() or not llm_client.supports_files_api():
            return None

        now = datetime.now(timezone.utc)
        expires = ctx.gemini_file_expires_at
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)

        if ctx.gemini_file_name and expires and expires > now:
            try:
                return llm_client.get_file(ctx.gemini_file_name)
            except Exception:
                logger.info(
                    "Cached Gemini file %s expired or unavailable; re-hydrating from DB.",
                    ctx.gemini_file_name,
                )

        if not ctx.full_context_blob:
            return None

        new_name, new_expiry = self._upload_context_blob(
            session_id=ctx.session_id,
            blob=ctx.full_context_blob,
            llm_client=llm_client,
        )
        if new_name:
            repo.update_gemini_file_cache(ctx.id, new_name, new_expiry)
            try:
                return llm_client.get_file(new_name)
            except Exception:
                return None
        return None

    @staticmethod
    def build_static_telemetry_summary(
        ctx: RepositoryContext, files: List[RepoFile], top_n: int = 12
    ) -> str:
        """Render deterministic AST metrics into a prompt-ready summary table."""
        lines = [
            f"Repository: {ctx.repo_name}",
            f"Branch: {ctx.branch_name or 'N/A'} | Commit: {ctx.commit_hash or 'N/A'}",
            f"Files Indexed: {ctx.file_count} | Total Lines: {ctx.total_lines} | Avg Debt Score: {ctx.avg_debt_score}/100",
            f"Language Breakdown: {ctx.language_breakdown}",
            "",
            "Top Files Ranked by Deterministic Technical Debt Score:",
        ]
        for f in files[:top_n]:
            notes = []
            if f.metrics_json.get("bare_excepts"):
                notes.append(f"bare_excepts={f.metrics_json['bare_excepts']}")
            if f.metrics_json.get("long_functions"):
                notes.append(f"long_funcs={f.metrics_json['long_functions']}")
            if f.metrics_json.get("syntax_error"):
                notes.append(f"syntax_error={f.metrics_json['syntax_error']}")
            note_str = f" | notes: {', '.join(notes)}" if notes else ""
            lines.append(
                f"- {f.relative_path} [{f.language}] | debt={f.debt_score}/100 | "
                f"lines={f.line_count} | complexity={f.complexity_score} | "
                f"doc_cov={f.docstring_coverage}%{note_str}"
            )
        return "\n".join(lines)
