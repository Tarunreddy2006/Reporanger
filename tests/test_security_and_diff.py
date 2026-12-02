"""Tests for input security validators and unified diff calculation."""

from pathlib import Path
import pytest

from app.core.security import (
    safe_resolve_within,
    sanitize_output_filename,
    validate_github_url,
    validate_session_id,
)
from app.services.diff_service import compute_unified_diff


def test_validate_github_url_accepts_valid_and_rejects_unsafe() -> None:
    assert validate_github_url("https://github.com/owner/repo") == "https://github.com/owner/repo"
    assert validate_github_url("https://github.com/owner/repo.git") == "https://github.com/owner/repo.git"

    for bad_url in [
        "http://github.com/owner/repo",
        "https://evil.com/owner/repo",
        "https://github.com/owner/repo;rm -rf /",
        "file:///etc/passwd",
    ]:
        with pytest.raises(ValueError):
            validate_github_url(bad_url)


def test_path_traversal_protection(tmp_path: Path) -> None:
    assert sanitize_output_filename("../../etc/passwd") == "passwd"
    resolved = safe_resolve_within(tmp_path, "../../sub/agent.py")
    assert resolved.parent == tmp_path.resolve()
    assert resolved.name == "agent.py"

    with pytest.raises(ValueError):
        validate_session_id("../bad!")


def test_unified_diff_counts_lines_accurately() -> None:
    orig = "a = 1\nb = 2\nc = 3\n"
    new = "a = 1\nb = 20\nd = 4\n"
    res = compute_unified_diff(orig, new, "sample.py")

    assert "-b = 2" in res.unified_diff
    assert "+b = 20" in res.unified_diff
    assert res.lines_added == 2
    assert res.lines_removed == 2
