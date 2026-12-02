"""Deterministic AST and heuristic static code analyzer for technical debt scoring."""

import ast
from dataclasses import dataclass, field
import json
import re
from typing import Any, Dict, List, Optional, Tuple


LANGUAGE_MAP = {
    ".py": "Python",
    ".js": "JavaScript",
    ".ts": "TypeScript",
    ".jsx": "React JSX",
    ".tsx": "React TSX",
    ".html": "HTML",
    ".css": "CSS",
    ".java": "Java",
    ".cpp": "C++",
    ".c": "C",
    ".h": "C/C++ Header",
    ".hpp": "C++ Header",
    ".md": "Markdown",
    ".json": "JSON",
    ".sql": "SQL",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
    ".sh": "Shell",
    ".rb": "Ruby",
    ".go": "Go",
    ".rs": "Rust",
    ".php": "PHP",
    ".cs": "C#",
    ".swift": "Swift",
    ".kt": "Kotlin",
}

TODO_RE = re.compile(r"\b(TODO|FIXME|HACK|XXX|BUG)\b", re.IGNORECASE)
FUNC_RE = re.compile(r"\b(function|def|func|fn|public|private|protected)\b")
CLASS_RE = re.compile(r"\b(class|struct|interface|enum)\b")


@dataclass
class FileMetrics:
    """Deterministic static analysis results for a single source file."""

    language: str
    line_count: int
    function_count: int = 0
    class_count: int = 0
    complexity_score: float = 1.0
    docstring_coverage: float = 100.0
    debt_score: float = 0.0
    metrics_json: Dict[str, Any] = field(default_factory=dict)


class StaticAnalyzer:
    """Computes AST metrics (Python) and static heuristics (multi-language)."""

    @staticmethod
    def detect_language(extension: str) -> str:
        """Map file extension to human-readable programming language."""
        return LANGUAGE_MAP.get(extension.lower(), "Text")

    @classmethod
    def analyze_file(cls, relative_path: str, extension: str, content: str) -> FileMetrics:
        """Analyze source file content and produce normalized debt metrics."""
        language = cls.detect_language(extension)
        lines = content.splitlines()
        line_count = len(lines)
        todo_count = len(TODO_RE.findall(content))

        if extension.lower() == ".py":
            return cls._analyze_python(language, content, line_count, todo_count)
        return cls._analyze_generic(language, extension, content, lines, line_count, todo_count)

    @classmethod
    def _analyze_python(
        cls, language: str, content: str, line_count: int, todo_count: int
    ) -> FileMetrics:
        """Analyze Python source code via stdlib AST traversal."""
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            return FileMetrics(
                language=language,
                line_count=line_count,
                complexity_score=10.0,
                docstring_coverage=0.0,
                debt_score=92.0,
                metrics_json={
                    "syntax_error": f"Line {exc.lineno}: {exc.msg}",
                    "todo_count": todo_count,
                },
            )

        functions: List[Dict[str, Any]] = []
        classes: List[str] = []
        imports: List[str] = []
        bare_excepts = 0
        global_stmts = 0
        branch_points = 1
        documented_items = 0
        total_documentable = 1  # Module itself

        if ast.get_docstring(tree):
            documented_items += 1

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                total_documentable += 1
                has_doc = ast.get_docstring(node) is not None
                if has_doc:
                    documented_items += 1
                end_ln = getattr(node, "end_lineno", node.lineno)
                span = max(1, end_ln - node.lineno + 1)
                functions.append(
                    {
                        "name": node.name,
                        "line": node.lineno,
                        "lines": span,
                        "has_docstring": has_doc,
                    }
                )
            elif isinstance(node, ast.ClassDef):
                total_documentable += 1
                if ast.get_docstring(node) is not None:
                    documented_items += 1
                classes.append(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
                elif node.module:
                    imports.append(node.module)
            elif isinstance(node, ast.ExceptHandler):
                branch_points += 1
                if node.type is None:
                    bare_excepts += 1
            elif isinstance(node, ast.Global):
                global_stmts += 1
            elif isinstance(
                node,
                (
                    ast.If,
                    ast.For,
                    ast.AsyncFor,
                    ast.While,
                    ast.With,
                    ast.AsyncWith,
                    ast.IfExp,
                    ast.comprehension,
                ),
            ):
                branch_points += 1
            elif isinstance(node, ast.BoolOp):
                branch_points += max(1, len(node.values) - 1)

        doc_coverage = round((documented_items / max(1, total_documentable)) * 100.0, 1)
        long_functions = [f["name"] for f in functions if f["lines"] > 50]
        missing_docs = [f["name"] for f in functions if not f["has_docstring"]]

        # Compute normalized 0-100 technical debt score
        debt = 0.0
        debt += min(25.0, (line_count / 500.0) * 25.0)
        debt += min(25.0, (branch_points / 40.0) * 25.0)
        debt += ((100.0 - doc_coverage) / 100.0) * 20.0
        debt += min(15.0, bare_excepts * 7.5 + global_stmts * 5.0)
        debt += min(15.0, len(long_functions) * 5.0 + todo_count * 2.5)
        debt_score = round(min(100.0, debt), 1)

        return FileMetrics(
            language=language,
            line_count=line_count,
            function_count=len(functions),
            class_count=len(classes),
            complexity_score=float(branch_points),
            docstring_coverage=doc_coverage,
            debt_score=debt_score,
            metrics_json={
                "imports_count": len(imports),
                "bare_excepts": bare_excepts,
                "global_statements": global_stmts,
                "long_functions": long_functions[:10],
                "missing_docstrings": missing_docs[:15],
                "todo_count": todo_count,
                "symbols": [f["name"] for f in functions[:20]] + classes[:10],
            },
        )

    @classmethod
    def _analyze_generic(
        cls,
        language: str,
        extension: str,
        content: str,
        lines: List[str],
        line_count: int,
        todo_count: int,
    ) -> FileMetrics:
        """Heuristic static metrics for non-Python source files."""
        if extension.lower() in {".md", ".json", ".yaml", ".yml", ".toml"}:
            return FileMetrics(
                language=language,
                line_count=line_count,
                complexity_score=1.0,
                docstring_coverage=100.0,
                debt_score=round(min(30.0, todo_count * 5.0 + line_count / 200.0), 1),
                metrics_json={"todo_count": todo_count, "config_or_doc": True},
            )

        func_count = len(FUNC_RE.findall(content))
        class_count = len(CLASS_RE.findall(content))
        branch_keywords = len(
            re.findall(r"\b(if|else if|elif|for|while|switch|catch|&&|\|\|)\b", content)
        )
        comment_lines = sum(
            1 for ln in lines if ln.strip().startswith(("//", "#", "/*", "*"))
        )
        doc_cov = round(min(100.0, (comment_lines / max(1, line_count)) * 500.0), 1)

        debt = (
            min(30.0, (line_count / 500.0) * 30.0)
            + min(30.0, (branch_keywords / 45.0) * 30.0)
            + ((100.0 - doc_cov) / 100.0) * 20.0
            + min(20.0, todo_count * 4.0)
        )
        return FileMetrics(
            language=language,
            line_count=line_count,
            function_count=func_count,
            class_count=class_count,
            complexity_score=float(max(1, branch_keywords + 1)),
            docstring_coverage=doc_cov,
            debt_score=round(min(100.0, debt), 1),
            metrics_json={"todo_count": todo_count, "comment_lines": comment_lines},
        )

    @staticmethod
    def verify_syntax(filename: str, content: str) -> Tuple[bool, str]:
        """Deterministically verify syntax validity of refactored code."""
        if not content.strip():
            return False, "Refactored content is empty."

        lower = filename.lower()
        if lower.endswith(".py"):
            try:
                ast.parse(content)
                return True, "Python AST syntax verification passed."
            except SyntaxError as exc:
                return False, f"Python SyntaxError at line {exc.lineno}: {exc.msg}"

        if lower.endswith(".json"):
            try:
                json.loads(content)
                return True, "JSON syntax verification passed."
            except json.JSONDecodeError as exc:
                return False, f"JSONDecodeError at line {exc.lineno}: {exc.msg}"

        return True, "Non-AST file basic non-empty verification passed."

    @staticmethod
    def extract_python_symbol_map(content: str) -> Dict[int, str]:
        """Map 1-based line numbers inside a Python file to their enclosing symbol name."""
        symbol_by_line: Dict[int, str] = {}
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return symbol_by_line

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                end_ln = getattr(node, "end_lineno", node.lineno)
                for ln in range(node.lineno, end_ln + 1):
                    symbol_by_line[ln] = node.name
        return symbol_by_line
