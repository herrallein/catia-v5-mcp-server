"""Offline tests for the Faz 2 read-only inspection tools (fake COM objects only)."""

from __future__ import annotations

import asyncio
import json
import struct
from types import SimpleNamespace

import pytest
from mcp.types import CallToolResult, ImageContent, TextContent

import catia_mcp.tools.part_design as part_design_module
from catia_mcp.agent_meta import (
    READ_ONLY_TOOLS,
    UnsupportedOperationError,
    classify_error,
)
from catia_mcp.imaging import bmp_to_png
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.inspection import InspectionTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

NEW_TOOLS = {
    "catia_get_tree", "catia_check_part", "catia_capture_view",
    "catia_activate_document", "catia_measure_angle",
}


class Coll:
    def __init__(self, items=None, *, name="", parent=None):
        self._items = list(items or [])
        self.Name = name
        self.Parent = parent

    @property
    def Count(self):
        return len(self._items)

    def Item(self, key):
        if isinstance(key, int):
            return self._items[key - 1]
        for item in self._items:
            if getattr(item, "Name", None) == key:
                return item
        raise KeyError(key)


def _bmp(width, height, pixel=lambda x, y: (x % 256, y % 256, 7)):
    """24-bit bottom-up BMP whose pixel (x, y) from the top has RGB pixel(x, y)."""
    stride = (width * 3 + 3) & ~3
    rows = []
    for y in range(height - 1, -1, -1):
        row = bytearray()
        for x in range(width):
            r, g, b = pixel(x, y)
            row += bytes((b, g, r))
        rows.append(bytes(row) + b"\x00" * (stride - width * 3))
    data = b"".join(rows)
    header = struct.pack("<2sIHHI", b"BM", 54 + len(data), 0, 0, 54)
    info = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(data), 0, 0, 0, 0)
    return header + info + data


def _png_pixels(png):
    import zlib

    width, height = struct.unpack(">II", png[16:24])
    idat = png.index(b"IDAT")
    length = struct.unpack(">I", png[idat - 4 : idat])[0]
    raw = zlib.decompress(png[idat + 4 : idat + 4 + length])
    stride = 1 + width * 3
    return width, height, [raw[y * stride + 1 : (y + 1) * stride] for y in range(height)]


# ── imaging ───────────────────────────────────────────────────


def test_png_downscale_keeps_every_kth_pixel_and_aspect():
    png = bmp_to_png(_bmp(10, 4), max_side=5)
    width, height, rows = _png_pixels(png)
    assert (width, height) == (5, 2)
    # k = 2: pixels at x = 0, 2, 4, 6, 8 of rows 0 and 2
    assert list(rows[0][0::3]) == [0, 2, 4, 6, 8]
    assert list(rows[1][1::3]) == [2] * 5


def test_png_without_limit_is_unchanged_size():
    width, height, _ = _png_pixels(bmp_to_png(_bmp(7, 3), max_side=100))
    assert (width, height) == (7, 3)


# ── registration ──────────────────────────────────────────────


def test_new_tools_are_read_only_and_listed_in_read_only_mode():
    assert NEW_TOOLS <= READ_ONLY_TOOLS
    server = CATIAMCPServer(read_only=True)
    try:
        assert NEW_TOOLS <= set(server._tool_router)
    finally:
        asyncio.run(server.close())


def test_server_passes_an_image_result_through(monkeypatch):
    async def run():
        server = CATIAMCPServer()
        monkeypatch.setattr(server.connection, "ensure_connected", lambda: None)
        image = CallToolResult(
            content=[
                TextContent(type="text", text="view"),
                ImageContent(type="image", data="AAAA", mimeType="image/png"),
            ]
        )
        monkeypatch.setattr(server.inspection_tools, "execute", lambda name, args: image)
        try:
            result = await server.call_tool("catia_capture_view", {})
            assert not result.isError
            assert [item.type for item in result.content] == ["text", "image"]
        finally:
            await server.close()

    asyncio.run(run())


# ── capture_view ──────────────────────────────────────────────


class Viewpoint:
    def __init__(self):
        self.origin = [1.0, 2.0, 3.0]
        self.sight = [0.0, 0.0, -1.0]
        self.up = [0.0, 1.0, 0.0]
        self.FieldOfView = 13.5
        self.calls = []

    def PutOrigin(self, v):
        self.origin = list(v)

    def PutSightDirection(self, v):
        self.sight = list(v)
        self.calls.append(("sight", list(v)))

    def PutUpDirection(self, v):
        self.up = list(v)


class Viewer:
    def __init__(self, bmp):
        self.Viewpoint3D = Viewpoint()
        self.bmp = bmp
        self.paths = []
        self.reframed = 0

    def Reframe(self):
        self.reframed += 1
        self.Viewpoint3D.origin = [9.0, 9.0, 9.0]

    def Update(self):
        pass

    def CaptureToFile(self, fmt, path):
        assert fmt == 4
        self.paths.append(path)
        with open(path, "wb") as fh:
            fh.write(self.bmp)


def _capture_conn(viewer):
    def evaluate(code, lang, func, args):
        v = args[0]
        return v.origin + v.sight + v.up + [v.FieldOfView]

    app = SimpleNamespace(SystemService=SimpleNamespace(Evaluate=evaluate))
    return SimpleNamespace(
        app=app,
        active_document=SimpleNamespace(Name="Part9.CATPart"),
        active_window=SimpleNamespace(ActiveViewer=viewer),
    )


def test_capture_view_returns_png_restores_camera_and_removes_file():
    import os

    viewer = Viewer(_bmp(40, 20))
    tools = InspectionTools(_capture_conn(viewer))
    result = tools.execute("catia_capture_view", {"view": "isometric", "max_px": 20})
    assert isinstance(result, CallToolResult)
    text, image = result.content
    assert image.mimeType == "image/png"
    import base64

    png = base64.b64decode(image.data)
    assert struct.unpack(">II", png[16:24]) == (20, 10)
    assert "camera put back" in text.text
    vp = viewer.Viewpoint3D
    assert ("sight", [-1, -1, -1]) in vp.calls
    assert (vp.origin, vp.sight, vp.up) == ([1.0, 2.0, 3.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0])
    assert not os.path.exists(viewer.paths[0])


def test_capture_view_keep_view_leaves_the_camera():
    viewer = Viewer(_bmp(4, 4))
    tools = InspectionTools(_capture_conn(viewer))
    result = tools.execute("catia_capture_view", {"fit": True, "keep_view": True})
    assert viewer.reframed == 1
    assert viewer.Viewpoint3D.origin == [9.0, 9.0, 9.0]
    assert "left on the new view" in result.content[0].text


def test_capture_view_restores_camera_when_capture_fails():
    viewer = Viewer(_bmp(4, 4))

    def broken(fmt, path):
        raise RuntimeError("capture failed")

    viewer.CaptureToFile = broken
    tools = InspectionTools(_capture_conn(viewer))
    with pytest.raises(RuntimeError):
        tools.execute("catia_capture_view", {"view": "top"})
    assert viewer.Viewpoint3D.origin == [1.0, 2.0, 3.0]


# ── tree and health ───────────────────────────────────────────


def _feature(name, kind, ok=True, inactive=False, sketch=None):
    shape = SimpleNamespace(Name=name, kind=kind, ok=ok, inactive=inactive)
    if sketch:
        shape.Sketch = SimpleNamespace(Name=sketch)
    return shape


def _part(shapes, geo_shapes=(), up_to_date=True):
    body = SimpleNamespace(
        Name="PartBody",
        Shapes=Coll(shapes),
        Sketches=Coll([SimpleNamespace(Name="Sketch.1")]),
    )
    geoset = SimpleNamespace(
        Name="Geometrical Set.1",
        HybridShapes=Coll(list(geo_shapes)),
        HybridSketches=Coll(),
        HybridBodies=Coll(),
    )
    for shape in geo_shapes:
        shape.Parent = SimpleNamespace(Parent=geoset)
    part = SimpleNamespace(
        Bodies=Coll([body]),
        HybridBodies=Coll([geoset]),
        Parameters=Coll([1, 2, 3]),
        InWorkObject=shapes[-1] if shapes else body,
        MainBody=body,
        Parent=SimpleNamespace(
            Product=SimpleNamespace(PartNumber="Part9"),
            GetWorkbench=lambda name: SimpleNamespace(
                GetMeasurable=lambda ref: SimpleNamespace(Volume=1e-6)
            ),
        ),
        CreateReferenceFromObject=lambda obj: obj,
    )
    part.IsUpToDate = lambda obj: up_to_date if obj is part else obj.ok
    part.IsInactive = lambda obj: obj.inactive
    return part, body


def _tree_conn(part, body, name="Part9.CATPart"):
    def evaluate(code, lang, func, args):
        return getattr(args[0], "kind", "Body")

    return SimpleNamespace(
        app=SimpleNamespace(SystemService=SimpleNamespace(Evaluate=evaluate)),
        active_document=SimpleNamespace(Name=name, Part=part),
        get_active_part=lambda: part,
        get_active_part_body=lambda: body,
    )


def test_tree_lists_bodies_features_geosets_and_truncates(monkeypatch):
    import catia_mcp.tools.inspection as inspection

    monkeypatch.setattr(inspection, "resolve_in_work_body", lambda part: part.MainBody)
    shapes = [_feature("Pad.1", "Pad", sketch="Sketch.1"), _feature("Fillet.1", "ConstRadEdgeFillet")]
    part, body = _part(shapes, [SimpleNamespace(Name="Point.1", kind="HybridShapePointCoord")])
    tools = InspectionTools(_tree_conn(part, body))

    tree = json.loads(tools.execute("catia_get_tree", {"detailed": True}))
    assert tree["type"] == "CATPart" and tree["up_to_date"] is True
    assert tree["active_body"] == "PartBody" and tree["bodies"][0]["active"]
    assert tree["bodies"][0]["features"][0] == {
        "name": "Pad.1", "type": "Pad", "up_to_date": True, "deactivated": False,
        "sketch": "Sketch.1",
    }
    assert tree["geometrical_sets"][0]["elements"][0]["type"] == "HybridShapePointCoord"
    assert tree["parameters_count"] == 3

    small = json.loads(tools.execute("catia_get_tree", {"limit": 1}))
    assert [f["name"] for f in small["bodies"][0]["features"]] == ["Pad.1"]
    assert "3 more item(s)" in small["truncated"]


def test_check_part_names_the_features_in_error(monkeypatch):
    import catia_mcp.tools.inspection as inspection

    monkeypatch.setattr(inspection, "body_has_no_solid", lambda body: False)
    shapes = [_feature("Pad.1", "Pad"), _feature("Fillet.1", "ConstRadEdgeFillet", ok=False),
              _feature("Pocket.1", "Pocket", inactive=True)]
    part, body = _part(shapes, up_to_date=False)
    report = json.loads(InspectionTools(_tree_conn(part, body)).execute("catia_check_part", {}))
    assert report["healthy"] is False
    assert report["features_in_error"] == [
        {"name": "Fillet.1", "type": "ConstRadEdgeFillet", "body": "PartBody"}
    ]
    assert report["deactivated_features"] == ["Pocket.1"]
    assert "Fillet.1" in report["summary"] and "Deactivated: Pocket.1" in report["summary"]
    assert report["bodies"][0]["volume_mm3"] == 1000.0


def test_check_part_healthy_and_empty_body_not_measured(monkeypatch):
    import catia_mcp.tools.inspection as inspection

    monkeypatch.setattr(inspection, "body_has_no_solid", lambda body: True)
    part, body = _part([])
    part.Parent.GetWorkbench = lambda name: pytest.fail("an empty body must not be measured")
    report = json.loads(InspectionTools(_tree_conn(part, body)).execute("catia_check_part", {}))
    assert report["healthy"] is True and report["bodies"][0]["volume_mm3"] == 0.0


def test_tree_of_a_product_lists_components():
    child = SimpleNamespace(
        Name="A.1", PartNumber="A", Products=Coll(),
        ReferenceProduct=SimpleNamespace(Parent=SimpleNamespace(Name="A.CATPart")),
    )
    product = SimpleNamespace(PartNumber="Asm", Products=Coll([child]))
    conn = SimpleNamespace(
        app=None, active_document=SimpleNamespace(Name="Asm.CATProduct", Product=product)
    )
    tree = json.loads(InspectionTools(conn).execute("catia_get_tree", {}))
    assert tree["components"] == [{"name": "A.1", "part_number": "A", "document": "A.CATPart"}]


# ── activate_document ─────────────────────────────────────────


def _docs_conn(activate_works):
    state = {"active": "Asm.CATProduct", "windows": []}

    class Doc:
        def __init__(self, name):
            self.Name = name

        def Activate(self):
            if activate_works or self.Name in state["windows"]:
                state["active"] = self.Name

        def NewWindow(self):
            state["windows"].append(self.Name)

    docs = Coll([Doc("Asm.CATProduct"), Doc("A.CATPart")])
    class App:
        @property
        def ActiveDocument(self):
            return SimpleNamespace(Name=state["active"])

    app = App()
    return SimpleNamespace(app=app, documents=docs), state


def test_activate_document_switches():
    conn, state = _docs_conn(activate_works=True)
    text = InspectionTools(conn).execute("catia_activate_document", {"name": "A.CATPart"})
    assert state["active"] == "A.CATPart" and "now the active" in text
    assert state["windows"] == []


def test_activate_component_part_is_refused_without_side_effects():
    conn, state = _docs_conn(activate_works=False)
    with pytest.raises(UnsupportedOperationError) as raised:
        InspectionTools(conn).execute("catia_activate_document", {"name": "A.CATPart"})
    assert state == {"active": "Asm.CATProduct", "windows": []}
    assert classify_error(raised.value, "catia_activate_document")[0] == "UNSUPPORTED_CAPABILITY"
    assert "Nothing changed" in str(raised.value)


def test_check_part_pending_update_is_not_an_error(monkeypatch):
    import catia_mcp.tools.inspection as inspection

    monkeypatch.setattr(inspection, "body_has_no_solid", lambda body: False)
    part, body = _part([_feature("Pad.1", "Pad")], up_to_date=False)
    report = json.loads(InspectionTools(_tree_conn(part, body)).execute("catia_check_part", {}))
    assert report["healthy"] is True and report["part_up_to_date"] is False
    assert "pending update" in report["summary"]


def test_activate_unknown_document_lists_the_open_ones():
    conn, _ = _docs_conn(activate_works=True)
    with pytest.raises(ValueError, match="Asm.CATProduct, A.CATPart"):
        InspectionTools(conn).execute("catia_activate_document", {"name": "B.CATPart"})


# ── closed sketch geometry ────────────────────────────────────


def test_closed_sketch_is_read_by_name_with_coordinates():
    elements = [
        SimpleNamespace(Name="AbsoluteAxis", kind="Axis2D"),
        SimpleNamespace(Name="Line.1", kind="Line2D", vals=[0, 0, 40, 0], Construction=False),
        SimpleNamespace(Name="Circle.1", kind="Circle2D", vals=[20, 10, 5], Construction=False),
        SimpleNamespace(Name="Point.1", kind="Point2D", vals=[0, 0], Construction=True),
    ]
    cst = SimpleNamespace(Name="Radius.1", Type=14, Status=0, Dimension=SimpleNamespace(Value=5))
    sketch = SimpleNamespace(Name="Sketch.2", GeometricElements=Coll(elements), Constraints=Coll([cst]))
    body = SimpleNamespace(Sketches=Coll([SimpleNamespace(Name="Sketch.1"), sketch]))
    part = SimpleNamespace(Bodies=Coll([body]), HybridBodies=Coll())

    def evaluate(code, lang, func, args):
        e = args[0]
        return [e.kind, *getattr(e, "vals", [])]

    conn = SimpleNamespace(
        app=SimpleNamespace(SystemService=SimpleNamespace(Evaluate=evaluate)),
        get_active_part=lambda: part,
    )
    tools = SketcherTools(conn)
    data = json.loads(tools.execute("catia_sketch_get_geometry", {"sketch_name": "Sketch.2"}))
    by_name = {e["name"]: e for e in data["elements"]}
    assert by_name["AbsoluteAxis"]["type"] == "axis" and "construction" not in by_name["AbsoluteAxis"]
    assert by_name["Line.1"]["start_mm"] == [0, 0] and by_name["Line.1"]["end_mm"] == [40, 0]
    assert by_name["Circle.1"]["center_mm"] == [20, 10] and by_name["Circle.1"]["radius_mm"] == 5
    assert by_name["Point.1"]["construction"] is True
    assert data["constraints"] == [{"name": "Radius.1", "type": "radius", "status": "ok", "status_code": 0, "value": 5}]
    assert data["open_for_editing"] is False

    with pytest.raises(ValueError, match="Sketch.1, Sketch.2"):
        tools.execute("catia_sketch_get_geometry", {"sketch_name": "Sketch.9"})
    with pytest.raises(ValueError, match="pass sketch_name"):
        tools.execute("catia_sketch_get_geometry", {})


# ── faces / edges with detail and filters ─────────────────────


def _cells_tools(monkeypatch, infos):
    body = SimpleNamespace(Name="PartBody", Shapes=Coll([1]))
    conn = SimpleNamespace(
        ensure_connected=lambda: None, hso=None, get_active_part_body=lambda: body,
        get_active_part=lambda: SimpleNamespace(Bodies=Coll([body])),
    )
    monkeypatch.setattr(
        part_design_module, "topology_references",
        lambda sel, body, kind, solid_only: list(range(len(infos))),
    )
    monkeypatch.setattr(
        MeasurementTools, "element_info",
        lambda self, kind, name, ref: {"element": name, **infos[ref]},
    )
    return PartDesignTools(conn)


def test_list_faces_filters_by_normal_and_area(monkeypatch):
    infos = [
        {"surface": "planar", "plane_normal": [0, 0, 1], "area_mm2": 800},
        {"surface": "planar", "plane_normal": [1, 0, 0], "area_mm2": 200},
        {"surface": "curved (no plane)", "area_mm2": 314},
        {"surface": "planar", "plane_normal": [0, 0, -1], "area_mm2": 50},
    ]
    tools = _cells_tools(monkeypatch, infos)
    data = json.loads(tools.execute("catia_list_faces", {"normal": "z", "min_area_mm2": 100}))
    assert [f["name"] for f in data["faces"]] == ["Face.1"]
    assert data["total"] == 4 and data["matching_filter"] == 1
    assert "element" not in data["faces"][0]
    curved = json.loads(tools.execute("catia_list_faces", {"surface": "curved"}))
    assert [f["name"] for f in curved["faces"]] == ["Face.3"]
    plain = json.loads(tools.execute("catia_list_faces", {"limit": 2}))
    assert plain["faces"] == [{"index": 1, "name": "Face.1"}, {"index": 2, "name": "Face.2"}]
    assert plain["truncated"].startswith("2 more")


def test_list_edges_filters_by_direction_and_curve(monkeypatch):
    infos = [
        {"curve": "line", "direction": [0, 0, -1], "length_mm": 10},
        {"curve": "line", "direction": [1, 0, 0], "length_mm": 40},
        {"curve": "circle", "length_mm": 31.4},
    ]
    tools = _cells_tools(monkeypatch, infos)
    vertical = json.loads(tools.execute("catia_list_edges", {"direction": "z"}))
    assert [e["name"] for e in vertical["edges"]] == ["Edge.1"]
    circles = json.loads(tools.execute("catia_list_edges", {"curve": "circle"}))
    assert [e["name"] for e in circles["edges"]] == ["Edge.3"]
    long = json.loads(tools.execute("catia_list_edges", {"min_length_mm": 20, "detail": True}))
    assert [e["name"] for e in long["edges"]] == ["Edge.2", "Edge.3"]


# ── angle and parameters ──────────────────────────────────────


def test_measure_angle_uses_get_angle_between(monkeypatch):
    seen = {}

    def evaluate(code, lang, func, args):
        seen["code"] = code
        return 90.0000001

    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        get_active_part=lambda: "part",
        app=SimpleNamespace(SystemService=SimpleNamespace(Evaluate=evaluate)),
    )
    tools = MeasurementTools(conn)
    monkeypatch.setattr(tools, "_resolve_reference", lambda part, name: name)
    monkeypatch.setattr(
        tools, "_spa_workbench", lambda: SimpleNamespace(GetMeasurable=lambda ref: ref)
    )
    data = json.loads(tools.execute("catia_measure_angle", {"element1": "Face.1", "element2": "Face.2"}))
    assert data["angle_deg"] == 90.0 and "GetAngleBetween" in seen["code"]


def test_get_parameters_reports_type_display_and_truncation():
    params = [
        SimpleNamespace(Name=f"Part1\\Pad.{i}\\Length", kind="Length", Value=10.0 * i,
                        Comment="", ValueAsString=lambda i=i: f"{10 * i}mm")
        for i in range(1, 4)
    ]
    part = SimpleNamespace(Parameters=Coll(params))
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        get_active_part=lambda: part,
        app=SimpleNamespace(SystemService=SimpleNamespace(
            Evaluate=lambda code, lang, func, args: args[0].kind
        )),
    )
    data = json.loads(MeasurementTools(conn).execute("catia_get_parameters", {"limit": 2}))
    assert data[0] == {"name": "Part1\\Pad.1\\Length", "type": "length_mm", "value": 10.0,
                       "display": "10mm"}
    assert data[-1] == {"truncated": "1 more; raise limit or filter"}


# ── review follow-ups ─────────────────────────────────────────


def test_png_handles_odd_width_top_down_and_32_bit():
    bmp = bytearray(_bmp(11, 4))
    width, height, rows = _png_pixels(bmp_to_png(bytes(bmp), max_side=5))
    assert (width, height) == (4, 2)  # k = 3: x = 0, 3, 6, 9; rows 0 and 3
    assert list(rows[1][0::3]) == [0, 3, 6, 9] and list(rows[1][1::3]) == [3] * 4
    # top-down: negative height, rows stored first to last
    top_down = bytearray(bmp)
    struct.pack_into("<i", top_down, 22, -4)
    stride = (11 * 3 + 3) & ~3
    body = bytes(bmp[54:])
    top_down[54:] = b"".join(body[i * stride : (i + 1) * stride] for i in range(3, -1, -1))
    _, _, rows_td = _png_pixels(bmp_to_png(bytes(top_down)))
    assert list(rows_td[0][1::3]) == [0] * 11 and list(rows_td[3][1::3]) == [3] * 11
    # 32 bit
    px = bytes((10, 20, 30, 255)) * 2
    header = struct.pack("<2sIHHI", b"BM", 54 + 16, 0, 0, 54)
    info = struct.pack("<IiiHHIIiiII", 40, 2, 2, 1, 32, 0, 16, 0, 0, 0, 0)
    _, _, rows32 = _png_pixels(bmp_to_png(header + info + px + px))
    assert rows32[0] == bytes((30, 20, 10)) * 2


def test_unmeasured_cell_never_matches_a_filter(monkeypatch):
    infos = [{"surface": "planar", "plane_normal": [0, 0, 1], "area_mm2": 5}, None]
    tools = _cells_tools(monkeypatch, infos)

    def info(self, kind, name, ref):
        if infos[ref] is None:
            raise RuntimeError("no measurable")
        return {"element": name, **infos[ref]}

    monkeypatch.setattr(MeasurementTools, "element_info", info)
    curved = json.loads(tools.execute("catia_list_faces", {"surface": "curved"}))
    assert curved["faces"] == [] and curved["matching_filter"] == 0
    assert "1 face(s) could not be measured" in curved["unmeasured"]
    listed = json.loads(tools.execute("catia_list_faces", {"detail": True}))
    assert "error" in listed["faces"][1]


def test_unfiltered_detail_stops_measuring_at_the_limit(monkeypatch):
    infos = [{"surface": "planar", "area_mm2": i} for i in range(5)]
    tools = _cells_tools(monkeypatch, infos)
    measured = []
    monkeypatch.setattr(
        MeasurementTools, "element_info",
        lambda self, kind, name, ref: measured.append(ref) or {"element": name, **infos[ref]},
    )
    data = json.loads(tools.execute("catia_list_faces", {"detail": True, "limit": 2}))
    assert measured == [0, 1] and data["total"] == 5
    assert data["truncated"].startswith("3 more")


def test_activation_name_is_case_insensitive():
    conn, state = _docs_conn(activate_works=True)

    class Docs(Coll):
        def Item(self, key):
            if isinstance(key, str):
                key = {d.Name.lower(): d.Name for d in self._items}.get(key.lower(), key)
            return super().Item(key)

    conn.documents = Docs(conn.documents._items)
    text = InspectionTools(conn).execute("catia_activate_document", {"name": "a.catpart"})
    assert state["active"] == "A.CATPart" and "'A.CATPart' is now the active" in text


def test_check_part_skips_deactivated_and_names_the_geoset(monkeypatch):
    import catia_mcp.tools.inspection as inspection

    monkeypatch.setattr(inspection, "body_has_no_solid", lambda body: False)
    point = SimpleNamespace(Name="Point.1", kind="HybridShapePointCoord", ok=False)
    part, body = _part(
        [_feature("Pad.1", "Pad"), _feature("Pocket.1", "Pocket", ok=False, inactive=True)],
        [point],
    )
    del point.Parent  # the name must not come from Parent chains
    report = json.loads(InspectionTools(_tree_conn(part, body)).execute("catia_check_part", {}))
    assert report["deactivated_features"] == ["Pocket.1"]
    assert report["features_in_error"] == [
        {"name": "Point.1", "type": "HybridShapePointCoord", "geometrical_set": "Geometrical Set.1"}
    ]
    assert "catia_update_part" in report["summary"] and "delete" not in report["summary"]


def test_capture_restore_failure_does_not_hide_the_capture_error():
    viewer = Viewer(_bmp(4, 4))

    def broken_capture(fmt, path):
        raise RuntimeError("capture failed")

    def broken_restore(v):
        raise RuntimeError("restore failed")

    viewer.CaptureToFile = broken_capture
    viewer.Viewpoint3D.PutOrigin = broken_restore
    with pytest.raises(RuntimeError, match="capture failed"):
        InspectionTools(_capture_conn(viewer)).execute("catia_capture_view", {"view": "top"})


def test_sketch_open_for_editing_matches_by_name():
    tools = SketcherTools(SimpleNamespace())
    tools._active_sketch = SimpleNamespace(Name="Sketch.2")
    assert tools._is_open(SimpleNamespace(Name="Sketch.2"))
    assert not tools._is_open(SimpleNamespace(Name="Sketch.3"))
