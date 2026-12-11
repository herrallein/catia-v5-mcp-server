"""Offline tests for the Faz 5 tool fixes found in the agent evaluation:
isometric drawing views and adding an open document to an assembly."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.drawing import DraftingTools


class _Coll:
    def __init__(self, items):
        self.items = items

    @property
    def Count(self):  # noqa: N802 -- COM name
        return len(self.items)

    def Item(self, i):  # noqa: N802 -- COM name
        return self.items[i - 1]


def test_isometric_view_uses_define_isometric_view():
    calls = []
    gb = SimpleNamespace(
        DefineIsometricView=lambda *v: calls.append(("iso", v)),
        DefineFrontView=lambda *v: calls.append(("front", v)),
        Update=lambda: calls.append(("update",)),
    )
    view = SimpleNamespace(Name="Iso View", GenerativeBehavior=gb)
    sheet = SimpleNamespace(Name="Sheet.1", Views=SimpleNamespace(Add=lambda name: view))
    drawing = SimpleNamespace(Name="Drawing1.CATDrawing", Sheets=SimpleNamespace(ActiveSheet=sheet))
    part = SimpleNamespace(Name="Block.CATPart")
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        refresh_display=lambda: None,
        app=SimpleNamespace(ActiveDocument=drawing),
        documents=_Coll([part, drawing]),
    )
    text = DraftingTools(conn).execute(
        "catia_drawing_add_view", {"part_name": "Block.CATPart", "plane": "isometric"}
    )
    assert "isometric view" in text
    kind, vectors = calls[0]
    assert kind == "iso" and len(vectors) == 6
    h, v = vectors[:3], vectors[3:]
    assert abs(sum(a * b for a, b in zip(h, v))) < 1e-12  # perpendicular axes
    assert calls[-1] == ("update",)
    with pytest.raises(ValueError, match="isometric"):
        DraftingTools(conn).execute(
            "catia_drawing_add_view", {"part_name": "Block.CATPart", "plane": "iso"}
        )


def _assembly():
    added = []
    products = SimpleNamespace()
    products.items = []
    products.Count = 0

    def add(product):
        added.append(product)
        products.Count += 1
        return SimpleNamespace(Name=f"{product.PartNumber}.1")

    products.AddComponent = add
    asm = SimpleNamespace(Name="Asm.CATProduct", Product=SimpleNamespace(Products=products))
    part = SimpleNamespace(Name="CubeA.CATPart", Product=SimpleNamespace(PartNumber="CubeA"))
    conn = SimpleNamespace(
        refresh_display=lambda: None,
        active_document=asm,
        documents=_Coll([asm, part]),
        get_active_product=lambda: asm.Product,
    )
    return AssemblyTools(conn), added, part


def test_add_component_takes_an_open_document():
    tools, added, part = _assembly()
    text = tools.execute("catia_add_component", {"document_name": "CubeA.CATPart"})
    assert "component 'CubeA.1'" in text and added == [part.Product]
    with pytest.raises(LookupError, match="Open ones: Asm.CATProduct, CubeA.CATPart"):
        tools.execute("catia_add_component", {"document_name": "Nope.CATPart"})
    with pytest.raises(ValueError, match="to itself"):
        tools.execute("catia_add_component", {"document_name": "Asm.CATProduct"})


def test_add_component_needs_exactly_one_source():
    tools, _, _ = _assembly()
    for arguments in ({}, {"file_path": "a.CATPart", "document_name": "CubeA.CATPart"}):
        with pytest.raises(ValueError, match="exactly one"):
            tools.execute("catia_add_component", arguments)


def test_capture_view_fits_a_drawing_sheet_but_refuses_a_3d_view_name():
    from test_faz2_inspection import Viewer, _bmp, _capture_conn

    from catia_mcp.tools.inspection import InspectionTools

    class SheetViewer(Viewer):
        def __getattribute__(self, name):
            if name == "Viewpoint3D":
                raise AttributeError("2D window")
            return object.__getattribute__(self, name)

        def Reframe(self):  # noqa: N802 -- COM name
            self.reframed += 1

    viewer = SheetViewer(_bmp(40, 20))
    conn = _capture_conn(viewer)
    conn.active_document = SimpleNamespace(Name="Drawing1.CATDrawing")
    tools = InspectionTools(conn)
    text = tools.execute("catia_capture_view", {"fit": True}).content[0].text
    assert viewer.reframed == 1 and "sheet fitted" in text
    with pytest.raises(ValueError, match="'view' does not apply"):
        tools.execute("catia_capture_view", {"view": "top"})
