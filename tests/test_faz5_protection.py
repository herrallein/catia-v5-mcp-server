"""Offline tests for --protect-open-documents: only documents the server
created can be changed (fake COM objects only)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.server import CATIAMCPServer, parse_args


class _Docs:
    def __init__(self, docs):
        self.docs = docs

    @property
    def Count(self):  # noqa: N802 -- COM name
        return len(self.docs)

    def Item(self, i):  # noqa: N802 -- COM name
        return self.docs[i - 1]


def _doc(full_name):
    return SimpleNamespace(FullName=full_name, Name=full_name.rsplit("\\", 1)[-1])


def _server(protect=True):
    server = CATIAMCPServer(protect_open_documents=protect)
    user = _doc("C:\\work\\Bracket.CATPart")
    app = SimpleNamespace(Documents=_Docs([user]), ActiveDocument=user)
    server.connection.app = app
    server.connection.ensure_connected = lambda: None
    calls = []

    def execute(name, args):
        calls.append(name)
        if name == "catia_new_part":
            made = _doc(f"Part{len(app.Documents.docs)}.CATPart")
            app.Documents.docs.append(made)
            app.ActiveDocument = made
        if name == "catia_close_document":
            app.Documents.docs.remove(app.ActiveDocument)
            app.ActiveDocument = app.Documents.docs[0]
        if name == "catia_open_document":
            opened = _doc("C:\\work\\Other.CATPart")
            app.Documents.docs.append(opened)
            app.ActiveDocument = opened
        return "done"

    module = SimpleNamespace(execute=execute)
    for name in (
        "catia_pad", "catia_new_part", "catia_list_features", "catia_set_view",
        "catia_close_document", "catia_open_document", "catia_add_component",
        "catia_export",
    ):
        server._tool_router[name] = module
    return server, app, calls


def _close(server):
    server._executor.shutdown(wait=False)


def test_only_documents_the_server_created_can_be_changed():
    server, app, calls = _server()
    try:
        refused = server._execute_tool("catia_pad", {"height": 5})
        assert refused.structuredContent["code"] == "PROTECTED_DOCUMENT"
        assert refused.structuredContent["effects"]["modified"] is False
        assert not server._execute_tool("catia_list_features", {}).isError
        assert not server._execute_tool("catia_set_view", {"view": "top"}).isError
        assert not server._execute_tool("catia_new_part", {}).isError
        assert not server._execute_tool("catia_pad", {"height": 5}).isError  # own part
        assert server.status()["own_documents"] == ["Part1.CATPart"]
        # a user file opened later is protected too
        server._execute_tool("catia_open_document", {"file_path": "C:\\work\\Other.CATPart"})
        later = server._execute_tool("catia_pad", {"height": 5})
        assert later.structuredContent["code"] == "PROTECTED_DOCUMENT"
        assert calls.count("catia_pad") == 1
    finally:
        _close(server)


def test_closing_forgets_and_overwrite_and_foreign_components_are_refused():
    server, app, calls = _server()
    try:
        server._execute_tool("catia_new_part", {})
        server._execute_tool("catia_close_document", {"save": False})
        assert server.status()["own_documents"] == []
        over = server._execute_tool("catia_export", {"file_path": "C:\\x.stp", "overwrite": True})
        assert over.structuredContent["code"] == "PROTECTED_DOCUMENT"
        foreign = server._execute_tool(
            "catia_add_component", {"document_name": "Bracket.CATPart"}
        )
        assert foreign.structuredContent["code"] == "PROTECTED_DOCUMENT"
        assert "catia_add_component" not in calls and "catia_export" not in calls
    finally:
        _close(server)


def test_protection_fails_closed_when_the_active_document_is_unknown():
    server, app, calls = _server()

    class NoActive:
        Documents = app.Documents

        @property
        def ActiveDocument(self):  # noqa: N802 -- COM name
            raise RuntimeError("no window")

    server.connection.app = NoActive()
    try:
        refused = server._execute_tool("catia_pad", {"height": 5})
        assert refused.structuredContent["code"] == "PROTECTED_DOCUMENT"
        assert calls == []
    finally:
        _close(server)


def test_protection_resets_with_the_connection_and_excludes_the_script_tool():
    server, app, calls = _server()
    try:
        server._execute_tool("catia_new_part", {})
        server.connection._notify_reset()
        assert server.status()["own_documents"] == []
    finally:
        _close(server)
    with pytest.raises(ValueError, match="exclude each other"):
        CATIAMCPServer(protect_open_documents=True, enable_script=True)


def test_protection_is_off_by_default():
    server, app, calls = _server(protect=False)
    try:
        assert not server._execute_tool("catia_pad", {"height": 5}).isError
        assert calls == ["catia_pad"] and server.status()["protection"] is False
    finally:
        _close(server)
    assert parse_args([]).protect_open_documents is False
    assert parse_args(["--protect-open-documents"]).protect_open_documents is True
