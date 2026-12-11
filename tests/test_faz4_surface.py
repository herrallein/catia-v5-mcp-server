"""Offline tests for the Faz 4 MCP surface: resources, prompts, structured
output, the optional script tool and documentation counts (no CATIA)."""

from __future__ import annotations

import asyncio
import collections
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator, validate
from mcp.types import CallToolResult, ImageContent, TextContent

from catia_mcp import guides
from catia_mcp.agent_meta import (
    INSTRUCTIONS,
    OUTPUT_SCHEMA,
    READ_ONLY_TOOLS,
    STRUCTURED_TOOLS,
)
from catia_mcp.server import CATIAMCPServer, failure, parse_args, structured_success
from catia_mcp.tools.script import SCRIPT_TOOL, ScriptTools

REPO = Path(__file__).resolve().parents[1]


def _server(**kwargs) -> CATIAMCPServer:
    return CATIAMCPServer(**kwargs)


def _close(server: CATIAMCPServer) -> None:
    server._executor.shutdown(wait=False)


# ── resources ─────────────────────────────────────────────────


def test_resources_are_listed_and_static_guides_read():
    uris = [resource["uri"] for resource in guides.RESOURCES]
    assert uris == [guides.WORKFLOWS_URI, guides.LIMITS_URI, guides.TREE_URI]
    server = _server(read_only=True)
    try:
        contents = asyncio.run(server.read_resource(guides.WORKFLOWS_URI))
        assert contents[0].content.startswith("# CATIA workflows")
        assert contents[0].mime_type == "text/markdown"
        limits = asyncio.run(server.read_resource(guides.LIMITS_URI))
        assert "empty body" in limits[0].content
        with pytest.raises(ValueError, match="Unknown resource"):
            asyncio.run(server.read_resource("catia://nope"))
    finally:
        _close(server)


def test_tree_resource_goes_through_the_tool_call_path():
    server = _server(read_only=True)
    calls = []

    async def fake_call(name, arguments):
        calls.append(name)
        return structured_success(name, json.dumps({"document": "Part9", "type": "Part"}))

    server.call_tool = fake_call
    try:
        contents = asyncio.run(server.read_resource(guides.TREE_URI))
    finally:
        _close(server)
    assert calls == ["catia_get_tree"]
    assert json.loads(contents[0].content) == {"document": "Part9", "type": "Part"}
    assert contents[0].mime_type == "application/json"


def test_tree_resource_raises_when_the_tree_cannot_be_read():
    server = _server(read_only=True)

    async def busy(name, arguments):
        return failure("CATIA_BUSY_OR_BLOCKED", "a dialog is open", "execute", False, name)

    server.call_tool = busy
    try:
        with pytest.raises(RuntimeError, match="CATIA_BUSY_OR_BLOCKED: a dialog is open"):
            asyncio.run(server.read_resource(guides.TREE_URI))
    finally:
        _close(server)


# ── prompts ───────────────────────────────────────────────────


def test_prompts_follow_the_mode():
    assert [p.name for p in guides.list_prompts(read_only=False)] == [
        "catia_model_part", "catia_inspect_part", "catia_make_drawing",
    ]
    assert [p.name for p in guides.list_prompts(read_only=True)] == ["catia_inspect_part"]
    with pytest.raises(ValueError, match="Unknown prompt"):
        guides.get_prompt("catia_model_part", {"description": "x"}, read_only=True)


def test_prompt_fills_arguments_and_defaults():
    result = guides.get_prompt("catia_model_part", {"description": "a 20 mm cube"}, False)
    text = result.messages[0].content.text
    assert "a 20 mm cube" in text and result.messages[0].role == "user"
    inspect = guides.get_prompt("catia_inspect_part", None, True).messages[0].content.text
    assert "(none: give the general summary)" in inspect
    drawing = guides.get_prompt("catia_make_drawing", {}, False).messages[0].content.text
    assert "front, top, right, isometric" in drawing
    with pytest.raises(ValueError, match="needs the argument 'description'"):
        guides.get_prompt("catia_model_part", {}, False)
    with pytest.raises(ValueError, match="needs the argument 'description'"):
        guides.get_prompt("catia_model_part", {"description": "   "}, False)


def test_every_tool_name_the_agent_reads_exists():
    server = _server(enable_script=True)
    try:
        names = {definition["name"] for definition in server._definitions}
        texts = [INSTRUCTIONS, guides.WORKFLOWS, guides.LIMITS, *guides.prompt_texts()]
        texts += [definition["description"] for definition in server._definitions]
    finally:
        _close(server)
    mentioned = set()
    for text in texts:
        mentioned |= set(re.findall(r"\bcatia_[a-z0-9_]*[a-z0-9]\b(?!_)", text))
    assert sorted(mentioned - names) == []


# ── structured output ─────────────────────────────────────────


def test_read_only_tools_declare_the_output_schema():
    Draft202012Validator.check_schema(OUTPUT_SCHEMA)
    server = _server()
    try:
        by_name = {definition["name"]: definition for definition in server._definitions}
    finally:
        _close(server)
    for name in READ_ONLY_TOOLS:
        has = "outputSchema" in by_name[name]
        assert has == (name in STRUCTURED_TOOLS), name
    assert "outputSchema" not in by_name["catia_capture_view"]
    assert "outputSchema" not in by_name["catia_pad"]


@pytest.mark.parametrize(
    ("text", "data", "message"),
    [
        ('{"total": 2}', {"total": 2}, "Answer in data."),
        ('[{"name": "Part1"}]', {"items": [{"name": "Part1"}]}, "1 item(s) in data.items."),
        ("Connected to CATIA V5R20", {}, "Connected to CATIA V5R20"),
    ],
)
def test_structured_success_keeps_the_text_and_matches_the_schema(text, data, message):
    result = structured_success("catia_list_documents", text)
    assert result.content[0].text == text and result.isError is False
    validate(result.structuredContent, OUTPUT_SCHEMA)
    assert result.structuredContent["data"] == data
    assert result.structuredContent["message"] == message


def test_failures_and_status_match_the_schema():
    validate(failure("NOT_FOUND", "no", "execute", False, "catia_list_faces").structuredContent,
             OUTPUT_SCHEMA)
    server = _server(read_only=True)
    try:
        status = asyncio.run(server.call_tool("catia_status", {}))
    finally:
        _close(server)
    validate(status.structuredContent, OUTPUT_SCHEMA)


def test_execute_wraps_read_only_answers_but_not_pictures_or_writes():
    server = _server()
    server.connection.ensure_connected = lambda: None
    answers = {
        "catia_list_documents": '[{"name": "Part1.CATPart"}]',
        "catia_capture_view": CallToolResult(
            content=[ImageContent(type="image", data="AA==", mimeType="image/jpeg"),
                     TextContent(type="text", text="view")]
        ),
        "catia_set_view": "View set to top",
    }
    module = SimpleNamespace(execute=lambda name, arguments: answers[name])
    for name in answers:
        server._tool_router[name] = module
    try:
        listed = server._execute_tool("catia_list_documents", {})
        picture = server._execute_tool("catia_capture_view", {})
        write = server._execute_tool("catia_set_view", {"view": "top"})
    finally:
        _close(server)
    validate(listed.structuredContent, OUTPUT_SCHEMA)
    assert listed.structuredContent["data"]["items"][0]["name"] == "Part1.CATPart"
    assert picture.structuredContent is None and picture.content[0].type == "image"
    assert write.structuredContent is None and write.content[0].text == "View set to top"


# ── script tool ───────────────────────────────────────────────


def test_script_tool_needs_the_flag_and_never_exists_read_only():
    plain, ro, enabled = _server(), _server(read_only=True, enable_script=True), _server(
        enable_script=True
    )
    try:
        assert SCRIPT_TOOL not in plain._tool_router
        assert SCRIPT_TOOL not in ro._tool_router
        definition = next(d for d in enabled._definitions if d["name"] == SCRIPT_TOOL)
        assert definition["annotations"].destructiveHint is True
        assert definition["annotations"].readOnlyHint is False
    finally:
        for server in (plain, ro, enabled):
            _close(server)
    assert parse_args(["--enable-script-tool"]).enable_script_tool is True
    assert parse_args([]).enable_script_tool is False


def test_script_tool_evaluates_and_checks_its_input():
    seen = {}

    def evaluate(code, language, function, args):
        seen.update(code=code, language=language, function=function, args=args)
        return (1.5, "a")

    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        refresh_display=lambda: None,
        app=SimpleNamespace(SystemService=SimpleNamespace(Evaluate=evaluate)),
    )
    tools = ScriptTools(conn)
    code = "Function Main(n)\n Main = Array(n, \"a\")\nEnd Function"
    out = json.loads(tools.execute(SCRIPT_TOOL, {"code": code, "args": [1.5]}))
    assert out == {"function": "Main", "result": [1.5, "a"]}
    assert seen["language"] == 0 and seen["function"] == "Main" and seen["args"] == [1.5]
    with pytest.raises(ValueError, match="does not define Function Other"):
        tools.execute(SCRIPT_TOOL, {"code": code, "function_name": "Other"})
    with pytest.raises(ValueError, match="identifier"):
        tools.execute(SCRIPT_TOOL, {"code": code, "function_name": "Main(); x"})
    with pytest.raises(ValueError, match="does not define"):  # only in a comment
        tools.execute(SCRIPT_TOOL, {"code": "' Function Main\nx = 1"})
    with pytest.raises(ValueError, match="MsgBox"):
        tools.execute(SCRIPT_TOOL, {"code": "Function Main\n MsgBox 1\nEnd Function"})
    seen.clear()
    conn.app.SystemService.Evaluate = lambda *a: float("inf")
    assert json.loads(tools.execute(SCRIPT_TOOL, {"code": code}))["result"] == "inf"


def test_call_timeout_ignores_non_finite_values(monkeypatch):
    from catia_mcp.server import DEFAULT_CALL_TIMEOUT_S, call_timeout_from_env

    for raw in ("inf", "nan", "-inf"):
        monkeypatch.setenv("CATIA_MCP_CALL_TIMEOUT", raw)
        assert call_timeout_from_env() == DEFAULT_CALL_TIMEOUT_S


def test_script_tool_over_http_needs_explicit_consent(monkeypatch):
    from catia_mcp import server as server_module

    monkeypatch.delenv("CATIA_MCP_ALLOW_SCRIPT_HTTP", raising=False)
    monkeypatch.setattr("catia_mcp.http_transport.check_bind", lambda host, token: None)
    with pytest.raises(SystemExit, match="CATIA_MCP_ALLOW_SCRIPT_HTTP"):
        server_module.main(["--http", "--enable-script-tool", "--token", "t"])


def test_pdf_that_catia_does_not_write_is_reported_unsupported(tmp_path):
    from catia_mcp.tools.export import ExportTools

    doc = SimpleNamespace(ExportData=lambda path, fmt: None, Name="Drawing1.CATDrawing")
    part = SimpleNamespace(ExportData=lambda path, fmt: None, Name="Part1.CATPart")
    conn = SimpleNamespace(ensure_connected=lambda: None, active_document=doc)

    class Alerts:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    conn.file_alerts_off = Alerts
    server = _server()
    server.connection = conn
    module = ExportTools(conn)
    server._tool_router["catia_export"] = module
    try:
        result = server._execute_tool("catia_export", {"file_path": str(tmp_path / "d.pdf")})
    finally:
        _close(server)
    assert result.structuredContent["code"] == "UNSUPPORTED_CAPABILITY"
    assert "File > Print" in result.structuredContent["message"]
    conn.active_document = part  # a part: the plain "not written" failure stays
    server = _server()
    server.connection = conn
    server._tool_router["catia_export"] = module
    try:
        result = server._execute_tool("catia_export", {"file_path": str(tmp_path / "p.pdf")})
    finally:
        _close(server)
    assert result.structuredContent["code"] != "UNSUPPORTED_CAPABILITY"


# ── documentation counts ──────────────────────────────────────


def test_readme_tool_counts_match_the_code():
    server = _server(enable_script=True)
    try:
        counts = collections.Counter(
            type(module).__module__.rsplit(".", 1)[-1] if module else "server"
            for module in server._tool_router.values()
        )
    finally:
        _close(server)
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    total = sum(counts.values()) - counts["script"]
    assert f"**{total} tools**" in readme
    listed = dict(
        (name, int(count))
        for name, count in re.findall(r"(\w+)\.py\s+#[^\n(]*\((\d+) tools?", readme)
    )
    modules = {name: count for name, count in counts.items() if name != "server"}
    assert listed == modules
