"""What the agent sees: schemas, annotations, instructions, error codes, time limits."""

import asyncio
import struct
import threading
import zlib
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from mcp.types import ListToolsRequest

import catia_mcp.connection as connection_module
from catia_mcp.agent_meta import (
    DESTRUCTIVE_TOOLS,
    IDEMPOTENT_TOOLS,
    INSTRUCTIONS,
    READ_ONLY_TOOLS,
    CATIANotRunningError,
    classify_error,
)
from catia_mcp.connection import CATIAConnection
from catia_mcp.files import output_target
from catia_mcp.imaging import bmp_size, bmp_to_png
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.export import ExportTools
from catia_mcp.tools.measurement import MeasurementTools


def listed_tools(read_only=False):
    async def run():
        server = CATIAMCPServer(read_only=read_only)
        try:
            handler = server.server.request_handlers[ListToolsRequest]
            return (await handler(ListToolsRequest(method="tools/list"))).root.tools
        finally:
            await server.close()

    return asyncio.run(run())


def test_every_schema_is_closed_documented_and_api_compatible():
    tools = listed_tools()
    assert len(tools) == 121
    for tool in tools:
        schema = tool.inputSchema
        Draft202012Validator.check_schema(schema)
        assert schema["type"] == "object", tool.name
        assert schema["additionalProperties"] is False, tool.name
        # The Claude API rejects these combinators at the top of input_schema.
        assert not {"anyOf", "oneOf", "allOf"} & set(schema), tool.name
        for prop, spec in schema.get("properties", {}).items():
            assert spec.get("description"), f"{tool.name}.{prop}"
        assert tool.description and tool.title


def test_annotations_follow_the_tool_classes():
    tools = {tool.name: tool for tool in listed_tools()}
    assert DESTRUCTIVE_TOOLS - {"catia_run_vbscript"} <= set(tools)  # opt-in tool
    assert IDEMPOTENT_TOOLS <= set(tools)
    assert READ_ONLY_TOOLS <= set(tools)
    for name, tool in tools.items():
        hints = tool.annotations
        assert hints.openWorldHint is False
        assert hints.readOnlyHint is (name in READ_ONLY_TOOLS)
        if name in READ_ONLY_TOOLS:
            assert hints.destructiveHint is False and hints.idempotentHint is True
        else:
            assert hints.destructiveHint is (name in DESTRUCTIVE_TOOLS)


def test_read_only_listing_matches_the_read_only_set():
    assert {tool.name for tool in listed_tools(read_only=True)} == READ_ONLY_TOOLS


def test_instructions_fit_the_client_limit_and_name_real_tools():
    assert 500 < len(INSTRUCTIONS) <= 4096
    names = {tool.name for tool in listed_tools()}
    import re

    mentioned = set(re.findall(r"catia_[a-z_]+[a-z](?![_*a-z])", INSTRUCTIONS))
    assert len(mentioned) > 10
    assert mentioned <= names, mentioned - names


def test_unknown_argument_is_rejected_before_com(monkeypatch):
    async def run():
        server = CATIAMCPServer()
        monkeypatch.setattr(
            server.connection, "ensure_connected", lambda: pytest.fail("COM accessed")
        )
        try:
            result = await server.call_tool("catia_pad", {"height": 10, "sketch": "Sketch.1"})
            assert result.isError and result.structuredContent["code"] == "INVALID_ARGUMENT"
            assert "sketch" in result.structuredContent["message"]
        finally:
            await server.close()

    asyncio.run(run())


class com_error(Exception):  # noqa: N801 -- same class name as pywintypes.com_error
    pass


@pytest.mark.parametrize(
    ("error", "code", "fragment"),
    [
        (
            com_error(-2147352567, "Exception occurred.",
                      (0, "CATIAPart", "The method AddNewPad failed", None, 0, -2147467259), None),
            "COM_ERROR",
            "The method AddNewPad failed [source CATIAPart, HRESULT 0x80020009]",
        ),
        (FileNotFoundError("No such file: 'x'"), "FILE_NOT_FOUND", "No such file"),
        (FileExistsError("exists"), "FILE_EXISTS", "exists"),
        (CATIANotRunningError("start CATIA"), "CATIA_NOT_RUNNING", "start CATIA"),
        (AttributeError("'NoneType' object has no attribute 'Name'"), "INTERNAL_ERROR", "server bug"),
        (AttributeError("<unknown>.AddNewRib"), "UNSUPPORTED_CAPABILITY", "catia_diagnose"),
        (ValueError("Unknown plane 'ab'"), "INVALID_ARGUMENT", "Unknown plane"),
        (KeyError("Body.9"), "OPERATION_FAILED", "Body.9"),
        (RuntimeError("No active document"), "OPERATION_FAILED", "No active document"),
    ],
)
def test_errors_are_classified(error, code, fragment):
    got_code, message = classify_error(error, "catia_pad")
    assert got_code == code
    assert fragment in message


def test_read_only_tool_failure_reports_model_unchanged(monkeypatch):
    async def run():
        server = CATIAMCPServer()
        monkeypatch.setattr(server.connection, "ensure_connected", lambda: None)

        def boom(name, arguments):
            raise RuntimeError("Part has no body")

        monkeypatch.setattr(server.measurement_tools, "execute", boom)
        try:
            result = await server.call_tool("catia_get_inertia", {})
            assert result.structuredContent["effects"]["modified"] is False
            assert result.structuredContent["recovery"]["next_actions"] == []
        finally:
            await server.close()

    asyncio.run(run())


def test_blocked_call_times_out_and_queued_call_is_dropped(monkeypatch):
    async def run():
        server = CATIAMCPServer(call_timeout=0.3)
        monkeypatch.setattr(server.connection, "ensure_connected", lambda: None)
        release = threading.Event()
        executed = []

        def execute(name, arguments):
            executed.append(name)
            if name == "catia_list_documents":
                release.wait(5)
            return name

        monkeypatch.setattr(server.document_tools, "execute", execute)
        try:
            first, second = await asyncio.gather(
                server.call_tool("catia_list_documents", {}),
                server.call_tool("catia_new_part", {}),
            )
            assert first.structuredContent["code"] == "CATIA_BUSY_OR_BLOCKED"
            assert "keeps running" in first.structuredContent["message"]
            assert first.structuredContent["effects"]["modified"] is False
            assert second.structuredContent["code"] == "CATIA_BUSY_OR_BLOCKED"
            assert "was NOT run" in second.structuredContent["message"]

            status = await server.call_tool("catia_status", {})
            assert not status.isError
            data = status.structuredContent["data"]
            assert data["worker_busy"] and data["current_tool"] == "catia_list_documents"

            release.set()
            await asyncio.sleep(0.2)
            idle = (await server.call_tool("catia_status", {})).structuredContent["data"]
            assert not idle["worker_busy"] and idle["queued_calls"] == 0
            assert executed == ["catia_list_documents"]  # catia_new_part never reached CATIA
        finally:
            release.set()
            await server.close()

    asyncio.run(run())


def test_status_is_available_in_read_only_mode_without_com(monkeypatch):
    async def run():
        server = CATIAMCPServer(read_only=True)
        monkeypatch.setattr(
            server.connection, "ensure_connected", lambda: pytest.fail("COM accessed")
        )
        try:
            result = await server.call_tool("catia_status", {})
            assert not result.isError and result.structuredContent["data"]["read_only"] is True
        finally:
            await server.close()

    asyncio.run(run())


def fake_com(monkeypatch, running):
    calls = []

    def get_active(progid):
        calls.append("attach")
        if not running:
            raise OSError("Operation unavailable")
        return SimpleNamespace(Caption="CATIA V5")

    def dispatch(progid):
        calls.append("launch")
        return SimpleNamespace(Caption="CATIA V5", Visible=False)

    monkeypatch.setattr(connection_module, "HAS_COM", True)
    monkeypatch.setattr(
        connection_module,
        "pythoncom",
        SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None),
        raising=False,
    )
    monkeypatch.setattr(
        connection_module,
        "win32com",
        SimpleNamespace(client=SimpleNamespace(GetActiveObject=get_active, Dispatch=dispatch)),
        raising=False,
    )
    return calls


def test_tools_never_start_catia(monkeypatch):
    calls = fake_com(monkeypatch, running=False)
    connection = CATIAConnection()
    with pytest.raises(CATIANotRunningError, match="start CATIA"):
        connection.ensure_connected()
    assert calls == ["attach"]
    assert "Launched" in connection.connect(launch=True)
    assert calls == ["attach", "attach", "launch"]


def test_read_only_server_refuses_to_launch(monkeypatch):
    calls = fake_com(monkeypatch, running=False)

    async def run():
        server = CATIAMCPServer(read_only=True)
        try:
            result = await server.call_tool("catia_connect", {"launch": True})
            assert result.isError and "read-only" in result.structuredContent["message"]
        finally:
            await server.close()

    asyncio.run(run())
    assert "launch" not in calls


def test_partial_write_never_replaces_the_users_file(tmp_path):
    target = tmp_path / "a.stp"
    target.write_bytes(b"USER")
    stale = tmp_path / "a.stp.catia-mcp-old"
    stale.write_bytes(b"OLDER BACKUP")
    with pytest.raises(RuntimeError, match="interrupted"):
        with output_target(str(target), overwrite=True) as path:
            with open(path, "wb") as handle:
                handle.write(b"PARTIAL")
            raise RuntimeError("interrupted")
    assert target.read_bytes() == b"USER"
    assert stale.read_bytes() == b"OLDER BACKUP"  # an older backup is never deleted
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.stp", "a.stp.catia-mcp-old"]


def test_save_as_needs_an_extension(tmp_path):
    doc = SimpleNamespace(Name="Part1.CATPart", Path="")
    tools = DocumentTools(doc_connection(doc, Alerts()))
    with pytest.raises(ValueError, match="no extension"):
        tools.execute("catia_save_document", {"file_path": str(tmp_path / "part")})


def test_transient_com_failure_keeps_the_open_sketch(monkeypatch):
    fake_com(monkeypatch, running=True)
    server = CATIAMCPServer()
    try:
        sketch = object()
        server.sketcher_tools._active_sketch = sketch
        server.connection.app = SimpleNamespace()  # Caption missing: looks dead once
        assert server.connection.is_connected is False
        server.connection.ensure_connected()
        assert server.sketcher_tools._active_sketch is sketch
    finally:
        asyncio.run(server.close())


def test_reconnect_forgets_cached_sketch_and_geoset(monkeypatch):
    fake_com(monkeypatch, running=True)
    server = CATIAMCPServer()
    try:
        server.sketcher_tools._active_sketch = object()
        server.gsd_tools._active_geoset_name = "Old_Set"
        server.connection.disconnect()
        assert server.sketcher_tools._active_sketch is None
        assert server.gsd_tools._active_geoset_name is None
    finally:
        asyncio.run(server.close())


class Alerts:
    def __init__(self):
        self.DisplayFileAlerts = True
        self.seen = []


def doc_connection(doc, app):
    connection = CATIAConnection()
    connection.app = app
    connection.ensure_connected = lambda: None
    type(connection)  # keep property access real
    return SimpleNamespace(
        active_document=doc,
        app=app,
        file_alerts_off=connection.file_alerts_off,
        ensure_connected=lambda: None,
    )


def test_save_refuses_unsaved_document_and_existing_file(tmp_path):
    app = Alerts()
    doc = SimpleNamespace(Name="Part1.CATPart", Path="")
    tools = DocumentTools(doc_connection(doc, app))
    with pytest.raises(ValueError, match="never been saved"):
        tools.execute("catia_save_document", {})
    target = tmp_path / "keep.CATPart"
    target.write_bytes(b"user data")
    with pytest.raises(FileExistsError, match="overwrite=true"):
        tools.execute("catia_save_document", {"file_path": str(target)})
    assert target.read_bytes() == b"user data"


def test_overwrite_restores_old_file_when_catia_fails(tmp_path):
    app = Alerts()
    target = tmp_path / "keep.CATPart"
    target.write_bytes(b"user data")

    def save_as(path):
        app.seen.append(app.DisplayFileAlerts)
        raise RuntimeError("disk full")

    doc = SimpleNamespace(Name="Part1.CATPart", Path="C:\\x", SaveAs=save_as)
    tools = DocumentTools(doc_connection(doc, app))
    with pytest.raises(RuntimeError, match="disk full"):
        tools.execute("catia_save_document", {"file_path": str(target), "overwrite": True})
    assert target.read_bytes() == b"user data"
    assert app.seen == [False] and app.DisplayFileAlerts is True
    assert [p.name for p in tmp_path.iterdir()] == ["keep.CATPart"]


def test_export_fails_when_no_file_is_written(tmp_path):
    app = Alerts()
    doc = SimpleNamespace(ExportData=lambda path, fmt: None)
    tools = ExportTools(doc_connection(doc, app))
    with pytest.raises(RuntimeError, match="was not written"):
        tools.execute("catia_export", {"file_path": str(tmp_path / "a.stp")})

    def write(path, fmt):
        with open(path, "wb") as handle:
            handle.write(b"ISO-10303-21;")

    doc.ExportData = write
    text = tools.execute("catia_export", {"file_path": str(tmp_path / "a.stp")})
    assert "13 bytes" in text and "STP" in text


def tiny_bmp(width=3, height=2):
    stride = (width * 3 + 3) & ~3
    pixels = bytearray()
    for y in range(height):  # bottom-up rows
        row = bytearray()
        for x in range(width):
            row += bytes((x * 10, y * 20, 200))  # B, G, R
        pixels += row + b"\x00" * (stride - len(row))
    header = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(pixels), 0, 0, 0, 0)
    file_header = b"BM" + struct.pack("<IHHI", 14 + 40 + len(pixels), 0, 0, 54)
    return file_header + header + bytes(pixels)


def test_bmp_converts_to_valid_png():
    bmp = tiny_bmp()
    png = bmp_to_png(bmp)
    assert bmp_size(bmp) == (3, 2)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png[16:24])
    assert (width, height) == (3, 2)
    idat_len = struct.unpack(">I", png[33:37])[0]
    raw = zlib.decompress(png[41 : 41 + idat_len])
    first_row = raw[1:10]  # top row = last BMP row (y=1)
    assert first_row[:3] == bytes((200, 20, 0))  # R, G, B of x=0
    assert first_row[3:6] == bytes((200, 20, 10))


def test_png_screenshot_is_really_png(tmp_path):
    app = Alerts()

    def capture(fmt, path):
        assert fmt == 4
        with open(path, "wb") as handle:
            handle.write(tiny_bmp())

    viewer = SimpleNamespace(CaptureToFile=capture)
    conn = doc_connection(None, app)
    conn.active_window = SimpleNamespace(ActiveViewer=viewer)
    tools = ExportTools(conn)
    target = tmp_path / "view.png"
    text = tools.execute("catia_screenshot", {"file_path": str(target)})
    assert target.read_bytes().startswith(b"\x89PNG")
    assert "3x2 px" in text
    assert sorted(p.name for p in tmp_path.iterdir()) == ["view.png"]


def test_output_target_rejects_folder(tmp_path):
    with pytest.raises(ValueError, match="folder"):
        with output_target(str(tmp_path)):
            pass


def test_inertia_script_removes_measure_object_on_error():
    script = MeasurementTools._VBS_INERTIA
    remove = script.index("oSPA.Inertias.Remove n")
    assert script.index("On Error Resume Next") < script.index("GetInertiaMatrix") < remove
    assert remove < script.index("Err.Raise")
