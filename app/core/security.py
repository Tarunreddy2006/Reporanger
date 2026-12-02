"""Input validation and filesystem security helpers."""

import re
from pathlib import Path
from urllib.parse import urlparse


GITHUB_REPO_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?$"
)
SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def validate_session_id(session_id: str) -> str:
    """Validate that a session identifier contains only safe characters."""
    if not session_id or not SAFE_SESSION_ID_RE.match(session_id):
        raise ValueError(
            "Invalid session_id: must be 4-64 alphanumeric, underscore, or hyphen characters."
        )
    return session_id


def validate_github_url(url: str) -> str:
    """Enforce strict HTTPS GitHub repository URL syntax to block command/SSRF injection."""
    cleaned = url.strip()
    if not GITHUB_REPO_RE.match(cleaned):
        raise ValueError(
            "Security Error: Only valid 'https://github.com/<owner>/<repo>' URLs are allowed."
        )
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        raise ValueError("Security Error: Repository host must be github.com over HTTPS.")
    return cleaned.rstrip("/")


def sanitize_output_filename(filename: str) -> str:
    """Strip directory traversal components and normalize an artifact filename."""
    base = Path(filename.strip()).name
    if not base or base in {".", ".."}:
        raise ValueError("Invalid output filename.")
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", base)
    return cleaned


def safe_resolve_within(root: Path, target_filename: str) -> Path:
    """Resolve a target path ensuring it cannot escape the intended root directory."""
    root_resolved = root.resolve()
    safe_name = sanitize_output_filename(target_filename)
    candidate = (root_resolved / safe_name).resolve()
    if candidate.parent != root_resolved and root_resolved not in candidate.parents:
        raise ValueError("Security Error: Path traversal attempt detected.")
    return candidate
