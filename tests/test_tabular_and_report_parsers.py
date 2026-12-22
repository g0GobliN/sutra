"""Recoverable tabular and structured test-report parsers.

Covers CSV/TSV/Markdown/SQL-style rows and JUnit XML, pytest JSON and Jest JSON
reports: detection, format preservation, evidence preservation, recovery by
id/bytes/lines/search, fail-open behaviour, off-mode historical output and
idempotence.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re

import pytest

from conftest import plugin_module

config = plugin_module("config")
core = plugin_module("core")
engine = plugin_module("engine")
parsers = plugin_module("parsers")
recovery = plugin_module("recovery")
store_module = plugin_module("store")

ID_RE = re.compile(r"su_[0-9a-f]{32}")
MODES = ("balanced", "aggressive", "beast")


def _tsv(rows: int = 240, failure_row: int = 120, extreme_row: int = 160) -> str:
    lines = ["id\temail\tcreated_at\tstatus\tlatency_ms"]
    for i in range(1, rows + 1):
        status = "failed" if i == failure_row else "active"
        latency = 999999 if i == extreme_row else i * 2
        lines.append(
            f"{i}\tuser{i}@example.com\t2026-10-{i % 28 + 1:02d}T09:00:00Z"
            f"\t{status}\t{latency}")
    return "\n".join(lines) + "\n"


def _csv(rows: int = 160, failure_row: int = 77) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["id", "name", "note", "value"])
    for i in range(1, rows + 1):
        note = 'needs "retry"' if i == failure_row else (
            'quoted, with comma' if i % 17 == 0 else "ok")
        name = f'user{i}, "quoted"' if i % 29 == 0 else f"user{i}"
        writer.writerow([i, name, note, i * 3])
    return buffer.getvalue()


def _markdown_table(rows: int = 120, failure_row: int = 61) -> str:
    lines = ["| id | name | status | latency_ms |",
             "| ---: | :--- | :---: | ---: |"]
    for i in range(1, rows + 1):
        status = "FAILED" if i == failure_row else "ok"
        latency = 888888 if i == 37 else i
        lines.append(f"| {i} | user{i} | {status} | {latency} |")
    return "\n".join(lines) + "\n"


def _pipe_table(rows: int = 160) -> str:
    lines = [" id | name", "----+------"]
    for i in range(1, rows + 1):
        lines.append(f" {i:2d} | user{i}")
    return "\n".join(lines) + "\n"


def _psql_table(rows: int = 300, special_row: int = 150) -> str:
    lines = [
        '$ psql -c "SELECT id, tenant, state, window_days FROM audit ORDER BY id"',
        "",
        " id   | tenant      | state    | window_days",
        "------+-------------+----------+-------------",
    ]
    for i in range(1, rows + 1):
        tenant = "atlas-42" if i == special_row else f"tenant-{i % 61:02d}"
        state = "failed" if i == special_row * 2 else (
            "pending" if i % 9 == 0 else "applied")
        lines.append(
            f" {i:4d} | {tenant:<11} | {state:<8} | {14 if i % 7 == 0 else 7}")
    lines.extend([f"({rows} rows)", "note: migration_id=20261218_retry",
                  "$ marker=psql"])
    return "\n".join(lines) + "\n"


def _junit(rows: int = 420) -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<testsuites tests="4" failures="1" errors="1" skipped="1">',
             '<testsuite name="store" tests="4">']
    for i in range(rows):
        lines.append(
            f'<testcase classname="tests.test_store.StoreTest" '
            f'name="test_ok_{i}" file="tests/test_store.py" time="0.01"/>')
    lines += [
        '<testcase classname="tests.test_store.StoreTest" '
        'name="test_restore_keeps_bytes" file="tests/test_store.py">',
        '  <failure message="assert 4 == 5" type="AssertionError">'
        'AssertionError: assert 4 == 5\n'
        '    at tests/test_store.py:41\n'
        '    detail-line-must-survive</failure>',
        '</testcase>',
        '<testcase classname="tests.test_store.StoreTest" '
        'name="test_setup_error" file="tests/test_store.py">',
        '  <error message="fixture database unavailable" '
        'type="RuntimeError">Traceback (most recent call last):\n'
        'RuntimeError: fixture database unavailable</error>',
        '</testcase>',
        '<testcase classname="tests.test_store.StoreTest" '
        'name="test_skipped_case"><skipped message="no db"/></testcase>',
        '</testsuite></testsuites>',
    ]
    return "\n".join(lines) + "\n"


def _pytest_json(rows: int = 360) -> str:
    tests = [
        {"nodeid": f"tests/test_store.py::test_ok_{i}",
         "outcome": "passed",
         "call": {"duration": 0.01, "outcome": "passed"}}
        for i in range(rows)
    ]
    tests += [
        {"nodeid": "tests/test_store.py::test_restore_keeps_bytes",
         "outcome": "failed",
         "call": {
             "duration": 0.1,
             "outcome": "failed",
             "crash": {"path": "tests/test_store.py", "lineno": 22,
                       "message": "assert 4 == 5"},
             "longrepr": ("tests/test_store.py:22: AssertionError\n"
                          "    assert 4 == 5\n"
                          "    stack-frame-pytest-json"),
         }},
        {"nodeid": "tests/test_store.py::test_fixture_error",
         "outcome": "error",
         "setup": {
             "duration": 0.01,
             "outcome": "error",
             "crash": {"message": "fixture database unavailable"},
             "longrepr": "ERROR at setup: fixture database unavailable",
         }},
        {"nodeid": "tests/test_store.py::test_skipped_case",
         "outcome": "skipped"},
    ]
    return json.dumps({
        "created": 1760000000.0,
        "duration": 1.25,
        "exitcode": 1,
        "root": "/work/project",
        "collectors": [],
        "environment": {},
        "summary": {
            "collected": rows + 3,
            "total": rows + 3,
            "passed": rows,
            "failed": 1,
            "error": 1,
            "skipped": 1,
        },
        "tests": tests,
    })


def _jest_json(rows: int = 360) -> str:
    passed = [
        {"ancestorTitles": ["store"], "failureDetails": [],
         "failureMessages": [], "fullName": f"store test ok {i}",
         "status": "passed", "title": f"test ok {i}"}
        for i in range(rows)
    ]
    passed.append(
        {"ancestorTitles": ["store"], "failureDetails": [],
         "failureMessages": [], "fullName": "store pending test",
         "status": "pending", "title": "pending test"})
    return json.dumps({
        "numFailedTestSuites": 1,
        "numFailedTests": 1,
        "numPassedTestSuites": 1,
        "numPassedTests": rows,
        "numPendingTests": 1,
        "numTodoTests": 0,
        "numTotalTests": rows + 2,
        "numRuntimeErrorTestSuites": 0,
        "success": False,
        "testResults": [
            {"name": "/work/project/tests/ok.test.js",
             "status": "passed", "message": "",
             "assertionResults": passed},
            {"name": "/work/project/tests/fail.test.js",
             "status": "failed", "message": "",
             "assertionResults": [
                 {"ancestorTitles": ["store"], "failureDetails":
                  [{"matcherResult": {"message": "expected 5 to equal 4"}}],
                  "failureMessages": [
                      "Error: expected 5 to equal 4\n"
                      "    at Object.<anonymous> "
                      "(/work/project/tests/fail.test.js:10:5)\n"
                      "    jest-stack-must-survive"],
                  "fullName": "store fails the sum check",
                  "status": "failed", "title": "fails the sum check"}
             ]},
        ],
    })


def _ref(sutra, payload: str):
    return engine.Ref(core._recovery_id(payload), 168)


def _cfg(monkeypatch, mode: str, tmp_path=None):
    monkeypatch.setenv("SUTRA_MODE", mode)
    monkeypatch.setenv("SUTRA_MAX_BYTES", "4096")
    if tmp_path is not None:
        monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
        monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    return config.resolve()


# --- tabular detection and format preservation -----------------------------

@pytest.mark.parametrize("text,format_name,delimiter", [
    (_tsv(), "tsv", "\t"),
    (_csv(), "csv", ","),
    (_markdown_table(), "markdown", "|"),
    (_pipe_table(), "pipe", "|"),
])
def test_tabular_detects_and_preserves_header_and_columns(
        text, format_name, delimiter):
    parser = parsers.TabularParser()
    assert parser.detect(text) is True
    shaped = parsers._parse_tabular_table(text, allow_marker=False, min_rows=8)
    assert shaped is not None
    assert shaped.format == format_name
    assert shaped.delimiter == delimiter
    header = text.splitlines()[0]
    result = parser.compress(
        text, parsers.Limits(10_000, 2_000, 1_000,
                             ref_id="su_" + "a" * 32, ttl_hours=168))
    assert result.changed is True
    assert result.marker_embedded is True
    lines = result.text.splitlines()
    assert lines[0] == header
    assert len(result.text.encode()) < len(text.encode())
    parsed = parsers._parse_tabular_table(
        result.text, allow_marker=True, min_rows=1)
    assert parsed is not None
    assert parsed.format == format_name
    assert parsed.header_cells == shaped.header_cells
    marker_line = next(line for line in lines if "[sutra: partial" in line)
    assert "id=su_" + "a" * 32 in marker_line
    assert "start=0" in marker_line
    assert f"end={len(text.encode())}" in marker_line
    assert marker_line.count("retrieve: sutra_restore") == 1


def test_csv_quoting_and_crlf_and_final_newline_are_preserved():
    text = _csv().replace("\n", "\r\n")
    parser = parsers.TabularParser()
    result = parser.compress(
        text, parsers.Limits(10_000, 2_000, 1_000,
                             ref_id="su_" + "b" * 32))
    assert result.changed is True
    assert "\r\n" in result.text
    assert result.text.endswith("\r\n")
    assert "\n" not in result.text.replace("\r\n", "")
    rows = list(csv.reader(io.StringIO(result.text)))
    assert len({len(row) for row in rows}) == 1
    assert rows[0] == ["id", "name", "note", "value"]
    assert any("[sutra: partial" in cell for cell in rows[-1])

    no_final = _tsv().rstrip("\n")
    result2 = parser.compress(
        no_final, parsers.Limits(10_000, 2_000, 1_000,
                                 ref_id="su_" + "c" * 32))
    assert result2.changed is True
    assert not result2.text.endswith("\n")


def test_tabular_keeps_failure_anomaly_and_numeric_extreme_rows():
    text = _tsv(rows=240, failure_row=120, extreme_row=160)
    result = parsers.TabularParser().compress(
        text, parsers.Limits(10_000, 2_000, 1_000,
                             ref_id="su_" + "d" * 32))
    assert result.changed is True
    assert "120\tuser120@example.com" in result.text
    assert "failed" in result.text
    assert "160\tuser160@example.com" in result.text
    assert "999999" in result.text
    assert "1\tuser1@example.com" in result.text
    assert "240\tuser240@example.com" in result.text

    md = _markdown_table(rows=120, failure_row=61)
    md_result = parsers.TabularParser().compress(
        md, parsers.Limits(10_000, 2_000, 1_000,
                           ref_id="su_" + "e" * 32))
    assert md_result.changed is True
    assert "| 61 | user61 | FAILED |" in md_result.text
    assert "| 37 | user37 | ok | 888888 |" in md_result.text


def test_tabular_does_not_trigger_on_prose_json_or_non_tables():
    parser = parsers.TabularParser()
    prose = (
        "This is an ordinary paragraph, with commas, and clauses that vary.\n"
        "Another sentence, with a different number of commas in it.\n"
        "Short prose line without any delimiter at all.\n") * 12
    assert parser.detect(prose) is False
    assert parser.compress(prose, parsers.Limits(5000, 2000, 1000)).changed is False
    json_text = json.dumps({"rows": [{"id": i, "name": f"u{i}"}
                                     for i in range(30)]})
    assert parser.detect(json_text) is False
    markdown_prose = (
        "# Heading\n\n"
        + "Some text with | a pipe in prose.\n" * 20)
    assert parser.detect(markdown_prose) is False
    small = "id,name\n1,a\n2,b\n3,c\n"
    assert parser.detect(small) is False
    assert parser.detect("") is False


def test_tabular_fails_open_when_output_would_not_fit_or_shrink():
    text = _tsv(rows=12)
    parser = parsers.TabularParser()
    too_small = parser.compress(
        text, parsers.Limits(80, 40, 40, ref_id="su_" + "f" * 32))
    assert too_small.changed is False
    assert too_small.text == text
    already = parser.compress(
        text, parsers.Limits(1, 1, 1, widen_failures=False))
    assert already.changed is False
    assert already.text == text


def test_tabular_is_deterministic_and_idempotent():
    text = _csv()
    limits = parsers.Limits(
        10_000, 2000, 1000, ref_id="su_" + "1" * 32, ttl_hours=168)
    parser = parsers.TabularParser()
    first = parser.compress(text, limits)
    second = parser.compress(text, limits)
    assert first == second
    again = parser.compress(first.text, limits)
    assert again.changed is False
    assert again.text == first.text
    assert parsers.PARSER_REGISTRY.find(first.text, mode_active=True) is None


# --- tabular recovery and clue visibility ----------------------------------

def test_tabular_middle_clue_is_restorable_by_search_bytes_and_full(
        sutra, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", tmp_path)
    text = _tsv(rows=900, failure_row=120, extreme_row=160)
    outcome = core.process_text(text, cfg=cfg, tool_name="sql")
    assert outcome.changed
    assert outcome.id and outcome.id in outcome.output
    assert len(outcome.output.encode()) < len(text.encode())
    assert "120\tuser120@example.com" in outcome.output  # anomaly visible
    assert "user450@example.com" not in outcome.output  # planted middle clue
    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    restored = json.loads(recovery.restore(
        {"id": outcome.id, "mode": "full", "max_bytes": 65_536},
        store=handle, session_id=""))
    assert restored["status"] == "ok"
    assert restored["content"] == text
    assert handle.read_bytes(handle.get(outcome.id).entry) == text.encode()
    searched = json.loads(recovery.restore(
        {"id": outcome.id, "mode": "search",
         "query": "user450@example.com", "context": 1},
        store=handle, session_id=""))
    assert searched["status"] == "ok"
    assert "user450@example.com" in searched["content"]
    first_page = json.loads(recovery.restore(
        {"id": outcome.id, "mode": "bytes", "start": 0, "end": 4096},
        store=handle, session_id=""))
    assert first_page["status"] == "ok"
    assert first_page["content"].startswith("id\temail")
    line_page = json.loads(recovery.restore(
        {"id": outcome.id, "mode": "lines", "start": 449, "end": 451},
        store=handle, session_id=""))
    assert line_page["status"] == "ok"
    assert "user450@example.com" in line_page["content"]


def test_tabular_marker_hint_parses_and_restores(sutra, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", tmp_path)
    text = _markdown_table(rows=300)
    outcome = core.process_text(text, cfg=cfg, tool_name="query")
    assert outcome.changed
    ids = ID_RE.findall(outcome.output)
    assert ids
    marker_line = next(line for line in outcome.output.splitlines()
                       if "[sutra: partial" in line)
    hint = re.search(r"sutra_restore\([^)]*\)", marker_line).group(0)
    import ast
    call = ast.parse(hint, mode="eval").body
    kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in call.keywords}
    assert kwargs["id"] in ids
    assert kwargs["mode"] == "bytes"
    assert kwargs["start"] == 0 and kwargs["end"] == len(text.encode())
    response = json.loads(sutra.recovery.handle_tool_call(
        {**kwargs, "max_bytes": 65_536}))
    assert response["status"] == "ok"
    assert response["content"] == text


def test_psql_table_with_command_and_footer_preserves_context_and_restores(
        sutra, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", tmp_path)
    text = _psql_table(rows=300, special_row=150)
    shape = parsers._parse_tabular_table(text, allow_marker=False, min_rows=8)
    assert shape is not None and shape.header_index == 2
    assert parsers.TabularParser().detect(text) is True
    assert parsers._might_be_new_parser_input(text) is True

    outcome = core.process_text(text, cfg=cfg, tool_name="bash",
                                 session_id="psql-context")
    assert outcome.changed and outcome.id and outcome.id in outcome.output
    assert outcome.rule == "parser:tabular"
    lines = outcome.output.splitlines()
    assert lines[0] == (
        '$ psql -c "SELECT id, tenant, state, window_days FROM audit ORDER BY id"')
    assert lines[1] == ""
    assert tuple(cell.strip() for cell in lines[2].split("|")) == shape.header_cells
    assert "note: migration_id=20261218_retry" in outcome.output
    assert outcome.output.rstrip().endswith("$ marker=psql")
    assert len(outcome.output.encode()) < len(text.encode()) // 10
    parsed = parsers._parse_tabular_table(
        outcome.output, allow_marker=True, min_rows=1)
    assert parsed is not None and parsed.format == "pipe"
    assert parsed.header_cells == shape.header_cells
    assert parsed.header_index == 2
    assert any("[sutra: partial" in row.raw for row in parsed.data)

    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    restored = json.loads(recovery.restore(
        {"id": outcome.id, "mode": "full", "max_bytes": 65_536},
        store=handle, session_id="psql-context"))
    assert restored["status"] == "ok"
    assert restored["content"] == text


# --- structured test report parsers ----------------------------------------

def test_junit_xml_counts_and_every_failure_are_preserved():
    text = _junit()
    parser = parsers.JUnitXmlParser()
    assert parser.detect(text) is True
    result = parser.compress(
        text, parsers.Limits(10_000, 2000, 1000,
                             ref_id="su_" + "2" * 32, ttl_hours=168))
    assert result.changed is True
    assert "passed=420 failed=1 errors=1 skipped=1 total=423" in result.text
    assert "test_restore_keeps_bytes" in result.text
    assert "assert 4 == 5" in result.text
    assert "detail-line-must-survive" in result.text
    assert "test_setup_error" in result.text
    assert "fixture database unavailable" in result.text
    assert "tests/test_store.py:41" in result.text
    assert "id=su_" + "2" * 32 in result.text
    assert "start=0" in result.text
    assert f"end={len(text.encode())}" in result.text
    assert len(result.text.encode()) < len(text.encode())


def test_pytest_json_counts_and_every_failure_are_preserved():
    text = _pytest_json()
    parser = parsers.PytestJsonParser()
    assert parser.detect(text) is True
    result = parser.compress(
        text, parsers.Limits(10_000, 2000, 1000,
                             ref_id="su_" + "3" * 32))
    assert result.changed is True
    assert "passed=360 failed=1 errors=1 skipped=1 total=363" in result.text
    assert "tests/test_store.py::test_restore_keeps_bytes" in result.text
    assert "assert 4 == 5" in result.text
    assert "stack-frame-pytest-json" in result.text
    assert "tests/test_store.py::test_fixture_error" in result.text
    assert "fixture database unavailable" in result.text
    assert "tests/test_store.py:22" in result.text
    assert "id=su_" + "3" * 32 in result.text
    assert len(result.text.encode()) < len(text.encode())


def test_jest_json_counts_and_every_failure_are_preserved():
    text = _jest_json()
    parser = parsers.JestJsonParser()
    assert parser.detect(text) is True
    result = parser.compress(
        text, parsers.Limits(10_000, 2000, 1000,
                             ref_id="su_" + "4" * 32))
    assert result.changed is True
    assert "passed=360 failed=1 errors=0 skipped=1 total=362" in result.text
    assert "store fails the sum check" in result.text
    assert "expected 5 to equal 4" in result.text
    assert "jest-stack-must-survive" in result.text
    assert "/work/project/tests/fail.test.js:10:5" in result.text
    assert "id=su_" + "4" * 32 in result.text
    assert len(result.text.encode()) < len(text.encode())


def test_report_parsers_fail_open_for_non_reports_malformed_and_zero_tests():
    junit = parsers.JUnitXmlParser()
    pytest_json = parsers.PytestJsonParser()
    jest_json = parsers.JestJsonParser()
    non_report_xml = "<project><item>value</item></project>"
    zero_junit = '<testsuite tests="0" failures="0"></testsuite>'
    malformed_junit = "<testsuite><testcase name='x'>"
    doctype_junit = (
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<testsuite><testcase name="x"><failure>&xxe;</failure>'
        '</testcase></testsuite>')
    generic_json = json.dumps({"tests": [{"id": 1}], "summary": {"ok": 1}})
    zero_pytest = json.dumps({
        "summary": {"passed": 0, "failed": 0, "total": 0},
        "tests": []})
    malformed_json = '{"tests": ['
    zero_jest = json.dumps({
        "numTotalTests": 0, "success": True,
        "testResults": [{"name": "x", "assertionResults": []}]})
    wrong_jest = json.dumps({"testResults": [{"name": "x"}],
                             "numTotalTests": 1, "success": True})
    for parser, payload in [
        (junit, non_report_xml), (junit, zero_junit),
        (junit, malformed_junit), (junit, doctype_junit),
        (pytest_json, generic_json), (pytest_json, zero_pytest),
        (pytest_json, malformed_json),
        (jest_json, generic_json), (jest_json, zero_jest),
        (jest_json, wrong_jest), (jest_json, malformed_json),
    ]:
        assert parser.detect(payload) is False, payload
        result = parser.compress(
            payload, parsers.Limits(1000, 500, 100,
                                    ref_id="su_" + "5" * 32))
        assert result.changed is False
        assert result.text == payload


def test_report_parsers_are_gated_by_widen_failures_flag():
    text = _junit()
    result = parsers.JUnitXmlParser().compress(
        text, parsers.Limits(10_000, 2000, 1000, widen_failures=False,
                             ref_id="su_" + "6" * 32))
    assert result.changed is False
    assert result.text == text


@pytest.mark.parametrize("kind, builder, name", [
    ("junit", _junit, "junit-xml"),
    ("pytest", _pytest_json, "pytest-json"),
    ("jest", _jest_json, "jest-json"),
])
def test_report_engine_integration_recovery_and_idempotence(
        kind, builder, name, sutra, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", tmp_path)
    text = builder(900)
    outcome = core.process_text(text, cfg=cfg, tool_name="test")
    assert outcome.changed, kind
    assert outcome.rule == f"parser:{name}"
    assert outcome.id and outcome.id in outcome.output
    assert len(outcome.output.encode()) < len(text.encode())
    assert "summary:" in outcome.output
    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    if len(text.encode()) <= 65_536:
        restored = json.loads(recovery.restore(
            {"id": outcome.id, "mode": "full"}, store=handle,
            session_id=""))
        assert restored["status"] == "ok"
        assert restored["content"] == text
    else:
        pages = []
        start = 0
        while True:
            body = json.loads(recovery.restore(
                {"id": outcome.id, "mode": "bytes", "start": start,
                 "end": len(text.encode()), "max_bytes": 65_536},
                store=handle, session_id=""))
            assert body["status"] == "ok"
            pages.append(body["content"])
            if not body.get("next"):
                break
            start = body["next"]["start"]
        assert "".join(pages) == text
    again = sutra.compress_result(outcome.output)
    assert again == outcome.output


@pytest.mark.parametrize("mode", MODES)
def test_report_and_tabular_parsers_work_in_every_active_mode(
        mode, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, mode, tmp_path)
    for builder in (_tsv, _junit, _pytest_json, _jest_json):
        text = builder(900)
        out, stats = engine.compress(
            text, ref=engine.Ref("su_" + "7" * 32, 168), cfg=cfg)
        assert stats.changed, mode
        assert stats.rule.startswith("parser:"), (mode, stats.rule)
        assert len(out.encode()) < len(text.encode())
        assert out.count("su_" + "7" * 32) >= 1
        again, again_stats = engine.compress(
            out, ref=engine.Ref("su_" + "7" * 32, 168), cfg=cfg)
        assert again == out
        assert again_stats.changed is False


def test_legacy_search_off_keeps_historical_output_for_new_parser_inputs(
        tmp_path, monkeypatch):
    """The legacy search-off bytes match the pre-parser output for these inputs."""
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    monkeypatch.setenv("SUTRA_SEARCH", "off")
    monkeypatch.setenv("SUTRA_MAX_BYTES", "4096")
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    cfg = config.resolve()
    assert cfg.enabled is True
    assert (cfg.mode, cfg.mode_source) == ("off", "legacy")
    expected_hashes = {
        _tsv: "9867bb7a40b617bc1af36ad0fc53313400df2e63ff1dd7265f890dd7fa039e6c",
        _csv: "3dfb00736afde8693dbd579a04c24f5262a3b930ab808c4fe6dba502f6a176f3",
        _markdown_table:
            "8ce4a6968ba6a3ead5efa5b1ebec03fb3daa7c708578020d50b369e6e8f84597",
        _junit: "753843caa3088aed3e2a816feed7104dad3cc9f6e3f1d4acb3ee93510d6e8a2d",
        _pytest_json:
            "0db4ff8ad2768972f139c4e03c2c6276aa0316a5cc5732712c3f9ddd589449e0",
        _jest_json:
            "7dac0f1b626172309cc9e844947b30d68fda81563a62fb323e1233412810a622",
    }
    for builder, expected_hash in expected_hashes.items():
        text = builder(300)
        out, stats = engine.compress(
            text, ref=engine.Ref("su_" + "8" * 32, 168), cfg=cfg)
        assert not stats.rule.startswith(("parser:tabular", "parser:junit-xml",
                                          "parser:pytest-json",
                                          "parser:jest-json")), stats.rule
        assert hashlib.sha256(out.encode()).hexdigest() == expected_hash, (
            builder.__name__, stats.rule)
        if builder in (_pytest_json, _jest_json):
            json.loads(out)  # historical JSON path remains valid JSON
        else:
            assert len(out.encode()) <= len(text.encode())


def test_off_mode_returns_new_parser_inputs_unchanged(
        tmp_path, monkeypatch):
    """`SUTRA_MODE=off` is a full disable, so these inputs stay byte-identical."""
    cfg = _cfg(monkeypatch, "off", tmp_path)
    assert cfg.enabled is False
    for builder in (_tsv, _csv, _markdown_table, _junit, _pytest_json, _jest_json):
        text = builder(300)
        out, stats = engine.compress(
            text, ref=engine.Ref("su_" + "8" * 32, 168), cfg=cfg)
        assert out == text, builder.__name__
        assert stats.changed is False
        assert stats.rule == "disabled"
        assert not stats.rule.startswith("parser:")
    assert not (tmp_path / "store").exists()
    assert not (tmp_path / "stats.jsonl").exists()


def test_new_parsers_are_in_registry_and_exported():
    names = {parser.name for parser in parsers.PARSER_REGISTRY}
    assert {"tabular", "junit-xml", "pytest-json", "jest-json"} <= names
    for cls in (parsers.TabularParser, parsers.JUnitXmlParser,
                parsers.PytestJsonParser, parsers.JestJsonParser):
        assert cls.__name__ in parsers.__all__

def test_default_install_balanced_compresses_new_formats_without_config(
        tmp_path, monkeypatch):
    """No mode variable means the installed default (balanced) compresses these."""
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    cfg = config.resolve()
    assert cfg.mode == "balanced"
    assert cfg.max_bytes == config.DEFAULT_MAX_BYTES
    cases = [
        (_tsv, 900, "user450@example.com"),
        (_csv, 1500, "user450,"),
        (_junit, 900, "test_ok_450"),
        (_pytest_json, 900, "test_ok_450"),
        (_jest_json, 900, "store test ok 450"),
    ]
    for builder, rows, clue in cases:
        text = builder(rows)
        assert len(text.encode()) > config.DEFAULT_MAX_BYTES
        outcome = core.process_text(text, cfg=cfg, tool_name="test")
        assert outcome.changed, builder.__name__
        assert outcome.rule.startswith("parser:"), outcome.rule
        assert outcome.id and outcome.id in outcome.output
        assert "sutra_restore" in outcome.output
        assert len(outcome.output.encode()) < len(text.encode())
        handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
        found = json.loads(recovery.restore(
            {"id": outcome.id, "mode": "search", "query": clue,
             "context": 1},
            store=handle, session_id=""))
        assert found["status"] == "ok", (builder.__name__, found)
        assert clue in found["content"]
