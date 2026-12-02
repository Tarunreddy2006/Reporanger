"""Unit tests for deterministic AST static code analysis and syntax verification."""

from app.services.static_analyzer import StaticAnalyzer


def test_python_ast_detects_bare_except_and_missing_docstrings() -> None:
    code = (
        "def risky(items):\n"
        "    for i in items:\n"
        "        try:\n"
        "            if i > 0 and i < 10:\n"
        "                print(i)\n"
        "        except:\n"
        "            pass\n"
    )
    metrics = StaticAnalyzer.analyze_file("risky.py", ".py", code)

    assert metrics.language == "Python"
    assert metrics.function_count == 1
    assert metrics.docstring_coverage == 0.0
    assert metrics.complexity_score >= 4.0
    assert metrics.metrics_json["bare_excepts"] == 1
    assert "risky" in metrics.metrics_json["missing_docstrings"]
    assert metrics.debt_score > 20.0


def test_python_well_documented_code_has_low_debt() -> None:
    code = (
        '"""Clean documented module."""\n\n'
        "def add(a: int, b: int) -> int:\n"
        '    """Add two integers."""\n'
        "    return a + b\n"
    )
    metrics = StaticAnalyzer.analyze_file("clean.py", ".py", code)

    assert metrics.docstring_coverage == 100.0
    assert metrics.metrics_json["bare_excepts"] == 0
    assert metrics.debt_score < 10.0


def test_verify_syntax_catches_invalid_python_and_json() -> None:
    ok_py, _ = StaticAnalyzer.verify_syntax("mod.py", "x = 1 + 2\n")
    bad_py, msg_py = StaticAnalyzer.verify_syntax("mod.py", "def broken(:\n  pass\n")
    ok_json, _ = StaticAnalyzer.verify_syntax("cfg.json", '{"ok": true}')
    bad_json, msg_json = StaticAnalyzer.verify_syntax("cfg.json", '{"bad": ')

    assert ok_py is True
    assert bad_py is False and "SyntaxError" in msg_py
    assert ok_json is True
    assert bad_json is False and "JSONDecodeError" in msg_json


def test_extract_python_symbol_map() -> None:
    code = "def alpha():\n    return 1\n\nclass Beta:\n    pass\n"
    smap = StaticAnalyzer.extract_python_symbol_map(code)
    assert smap[1] == "alpha"
    assert smap[4] == "Beta"
