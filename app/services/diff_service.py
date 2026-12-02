"""Unified diff computation and line-change telemetry."""

from dataclasses import dataclass
import difflib


@dataclass
class DiffResult:
    """Result of diffing original source against refactored output."""

    unified_diff: str
    lines_added: int
    lines_removed: int


def compute_unified_diff(
    original_content: str,
    refactored_content: str,
    file_path: str,
) -> DiffResult:
    """Compute a standard unified diff and count added/removed lines."""
    orig_lines = original_content.splitlines(keepends=True)
    new_lines = refactored_content.splitlines(keepends=True)

    diff_lines = list(
        difflib.unified_diff(
            orig_lines,
            new_lines,
            fromfile=f"a/{file_path}",
            tofile=f"b/{file_path}",
            lineterm="\n",
        )
    )

    added = 0
    removed = 0
    for line in diff_lines:
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1

    return DiffResult(
        unified_diff="".join(diff_lines),
        lines_added=added,
        lines_removed=removed,
    )
