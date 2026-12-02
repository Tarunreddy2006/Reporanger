"""Secure Git repository cloning and local source resolution."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import stat
import subprocess
from typing import Optional

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.security import validate_github_url, validate_session_id

logger = get_logger(__name__)


@dataclass
class ResolvedRepository:
    """Metadata and local filesystem handle for an ingested source repository."""

    root_path: Path
    source_type: str  # "github" | "local"
    repo_name: str
    source_url: str
    commit_hash: Optional[str]
    branch_name: Optional[str]
    should_cleanup: bool


def _handle_remove_readonly(func, path: str, exc_info) -> None:
    """Windows-safe rmtree error handler for read-only .git pack files."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def cleanup_clone_dir(path: Path) -> None:
    """Safely remove a temporary cloned repository directory."""
    if path.exists():
        try:
            shutil.rmtree(path, onerror=_handle_remove_readonly)
        except OSError as exc:
            logger.warning("Failed to remove temporary clone dir %s: %s", path, exc)


def _read_git_metadata(repo_dir: Path) -> tuple[Optional[str], Optional[str]]:
    """Capture current commit hash and branch name if directory is a Git repository."""
    commit_hash: Optional[str] = None
    branch_name: Optional[str] = None
    try:
        c_res = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if c_res.returncode == 0:
            commit_hash = c_res.stdout.strip() or None

        b_res = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if b_res.returncode == 0:
            branch_name = b_res.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return commit_hash, branch_name


class GitService:
    """Handles validated GitHub cloning and local workspace resolution."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def resolve_source(self, source: str, session_id: str) -> ResolvedRepository:
        """Resolve either an HTTPS GitHub URL or a local directory path."""
        validate_session_id(session_id)
        cleaned = source.strip()
        if not cleaned:
            raise ValueError("Repository URL or path cannot be empty.")

        if cleaned.startswith(("http://", "https://", "git@", "ssh://")):
            validated_url = validate_github_url(cleaned)
            target_dir = self.settings.temp_clone_dir / f"repo_{session_id}"
            cleanup_clone_dir(target_dir)
            target_dir.parent.mkdir(parents=True, exist_ok=True)

            logger.info("Cloning repository %s into %s", validated_url, target_dir)
            try:
                result = subprocess.run(
                    ["git", "clone", "--depth", "1", validated_url, str(target_dir)],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            except FileNotFoundError as exc:
                raise RuntimeError("Git executable is not installed on the host.") from exc
            except subprocess.TimeoutExpired as exc:
                cleanup_clone_dir(target_dir)
                raise RuntimeError("Git clone timed out after 120 seconds.") from exc

            if result.returncode != 0:
                cleanup_clone_dir(target_dir)
                raise RuntimeError(f"Git clone failed: {result.stderr.strip()}")

            repo_name = validated_url.rstrip("/").split("/")[-1].removesuffix(".git")
            commit_hash, branch_name = _read_git_metadata(target_dir)
            return ResolvedRepository(
                root_path=target_dir,
                source_type="github",
                repo_name=repo_name,
                source_url=validated_url,
                commit_hash=commit_hash,
                branch_name=branch_name,
                should_cleanup=True,
            )

        if not self.settings.allow_local_paths:
            raise ValueError("Local filesystem repository ingestion is disabled.")

        local_path = Path(cleaned).expanduser().resolve()
        if not local_path.exists() or not local_path.is_dir():
            raise FileNotFoundError(f"Local repository directory not found: {cleaned}")

        commit_hash, branch_name = _read_git_metadata(local_path)
        return ResolvedRepository(
            root_path=local_path,
            source_type="local",
            repo_name=local_path.name,
            source_url=str(local_path),
            commit_hash=commit_hash,
            branch_name=branch_name,
            should_cleanup=False,
        )
