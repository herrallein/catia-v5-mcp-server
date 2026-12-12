"""Offline tests for Faz 6: drawing view details, empty-view cleanup, the
unsupported view-geometry answer and the stricter evaluation checks."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from catia_mcp.agent_meta import UnsupportedOperationError
from catia_mcp.tools.drawing import DraftingTools, _remove_view
from catia_mcp.tools.inspection import InspectionTools, _sight_axis

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))
import run_eval  # noqa: E402


class _Views:
    def __init__(self, views):
        self.views = views

    @property
    def Count(self):  # noqa: N802 -- COM name
        return len(self.views)

    def Item(self, i):  # noqa: N802 -- COM name
        return self.views[i - 1]

    def Remove(self, i):  # noqa: N802 -- COM name
        del self.views[i - 1]


def _view(name, code, plane):
    return SimpleNamespace(Name=name, ViewType=code, Scale=1.0, GenerativeBehavior=plane)


def test_sight_axis():
    assert _sight_axis([1, 0, 0, 0, 1, 0]) == "+z"
    assert _sight_axis([1, 0, 0, 0, 0, 1]) == "-y"
    assert _sight_axis([-0.7071, 0.7071, 0, -0.4082, -0.4082, 0.8165]) is None


def test_view_details_skip_main_and_background_and_name_kinds():
    views = _Views([
        _view("Main View", 13, [1, 0, 0, 0, 1, 0]),
        _view("Background View", 0, [1, 0, 0, 0, 1, 0]),
        _view("Top", 1, [1, 0, 0, 0, 1, 0]),
        _view("Iso", 8, [-0.7071, 0.7071, 0, -0.4082, -0.4082, 0.8165]),
        _view("A-A", 9, [1, 0, 0, 0, 0, 1]),
    ])
    evaluate = lambda code, lang, func, args: args[0]  # noqa: E731
    conn = SimpleNamespace(app=SimpleNamespace(SystemService=SimpleNamespace(Evaluate=evaluate)))
    details = InspectionTools(conn)._view_details(views)
    assert [(d["name"], d["kind"], d["axis"]) for d in details] == [
        ("Top", "front", "+z"), ("Iso", "isometric", None), ("A-A", "section", "-y"),
    ]


def test_remove_view_and_add_view_cleanup():
    sheet = SimpleNamespace(Views=_Views([SimpleNamespace(Name="Main View")]))
    orphan = SimpleNamespace(Name="Orphan")
    sheet.Views.views.append(orphan)
    _remove_view(sheet, orphan)
    assert [v.Name for v in sheet.Views.views] == ["Main View"]

    broken = SimpleNamespace(Name="Front View")

    def add(name):
        sheet.Views.views.append(broken)
        return broken

    sheet.Views.Add = add
    drawing = SimpleNamespace(Name="Drawing1.CATDrawing", Sheets=SimpleNamespace(ActiveSheet=sheet))
    part = SimpleNamespace(Name="Block.CATPart")
    conn = SimpleNamespace(
        ensure_connected=lambda: None, refresh_display=lambda: None,
        app=SimpleNamespace(ActiveDocument=drawing),
        documents=_Views([part, drawing]),
    )
    with pytest.raises(AttributeError):  # no GenerativeBehavior: fails after Views.Add
        DraftingTools(conn).execute("catia_drawing_add_view", {"part_name": "Block.CATPart"})
    assert [v.Name for v in sheet.Views.views] == ["Main View"]


def test_view_geometry_of_a_generated_view_is_unsupported():
    axis = SimpleNamespace(Name="AbsoluteAxis")
    view = SimpleNamespace(Name="Top", GeometricElements=_Views([axis]))
    tools = DraftingTools(SimpleNamespace(ensure_connected=lambda: None))
    tools._find_view = lambda name: view
    with pytest.raises(UnsupportedOperationError, match="not exposed"):
        tools.execute("catia_drawing_list_view_geometry", {})


class _Control:
    def __init__(self):
        self.checked = []

    async def check_part(self, name, spec):
        self.checked.append(name)
        return []


def test_check_model_uses_the_active_result_document():
    task = {"checks": {"part": {}}}
    control = _Control()
    run = asyncio.run
    assert run(run_eval.check_model(control, task, ["A.CATPart", "B.CATPart"], "B.CATPart")) == []
    assert control.checked == ["B.CATPart"]
    problems = run(run_eval.check_model(control, task, ["A.CATPart"], "Part1.CATPart"))
    assert problems and "not the active document" in problems[0]
    assert run(run_eval.check_model(control, task, [], None)) == ["no new part document"]


def test_listing_ignores_catias_feature_catalogs():
    class Session:
        async def call_tool(self, tool, args):
            text = (
                '[{"name": "Part1.CATPart", "path": "C:\\\\w\\\\Part1.CATPart"},'
                ' {"name": "CATHangerSample.CATfct", "path": "C:\\\\B20\\\\x.CATfct"}]'
            )
            return SimpleNamespace(isError=False, content=[SimpleNamespace(text=text)])

    control = run_eval.Control(Session())
    assert asyncio.run(control.documents()) == ["Part1.CATPart"]


def test_assembly_constraints_refuse_topology_names():
    from catia_mcp.tools.assembly import AssemblyTools

    product = SimpleNamespace(
        Products=SimpleNamespace(Item=lambda name: SimpleNamespace(Name=name)),
        ReferenceProduct=SimpleNamespace(Name="Asm"),
    )
    with pytest.raises(ValueError, match="origin plane"):
        AssemblyTools._element_reference(product, "CubeA.1", "face.1 ")


def test_rect_pattern_explains_unusable_edges():
    from catia_mcp.tools.part_design import PartDesignTools

    def refuse(*args):
        raise RuntimeError("HRESULT 0x8000FFFF")

    part = SimpleNamespace(ShapeFactory=SimpleNamespace(AddNewRectPattern=refuse))
    conn = SimpleNamespace(
        ensure_connected=lambda: None, get_active_part=lambda: part,
        get_active_part_body=lambda: SimpleNamespace(),
    )
    tools = PartDesignTools(conn)
    tools._get_last_shape = lambda name=None: SimpleNamespace(Name="Pocket.1")
    tools._topo_reference = lambda kind, index: f"{kind}.{index}"
    tools._body_volume_mm3 = lambda part, body: 100.0
    with pytest.raises(ValueError, match="STRAIGHT edges"):
        tools._rect_pattern({
            "dir1_count": 5, "dir1_spacing": 15, "dir1_edge": "Edge.11",
            "dir2_edge": "Edge.3", "dir2_count": 1,
        })


def test_evaluate_keeps_the_active_document():
    from catia_mcp.connection import evaluate

    product = SimpleNamespace(Name="Asm.CATProduct")
    part = SimpleNamespace(Name="Arm.CATPart")
    app = SimpleNamespace(ActiveDocument=product)
    product.Activate = lambda: setattr(app, "ActiveDocument", product)

    def run(code, language, function, args):
        app.ActiveDocument = part  # what V5R20 did in the evaluation
        return [1, 2]

    app.SystemService = SimpleNamespace(Evaluate=run)
    assert evaluate(app, "code", 0, "f", []) == [1, 2]
    assert app.ActiveDocument is product


def _app_switching_to(part_doc, product, *, activate_works=True, fail=False):
    app = SimpleNamespace(ActiveDocument=product)
    calls = []

    def activate():
        calls.append("activate")
        if activate_works:
            app.ActiveDocument = product

    product.Activate = activate

    def run(code, language, function, args):
        if part_doc is not None:
            app.ActiveDocument = part_doc
        if fail:
            raise RuntimeError("script failed")
        return "value"

    app.SystemService = SimpleNamespace(Evaluate=run)
    return app, calls


def test_evaluate_leaves_an_unchanged_document_alone():
    from catia_mcp.connection import evaluate

    product = SimpleNamespace(Name="Asm.CATProduct")
    app, calls = _app_switching_to(None, product)
    assert evaluate(app, "c", 0, "f", []) == "value"
    assert calls == []


def test_evaluate_restores_the_document_when_the_script_fails():
    from catia_mcp.connection import evaluate

    product = SimpleNamespace(Name="Asm.CATProduct")
    app, calls = _app_switching_to(SimpleNamespace(Name="Arm.CATPart"), product, fail=True)
    with pytest.raises(RuntimeError, match="script failed"):
        evaluate(app, "c", 0, "f", [])
    assert calls == ["activate"] and app.ActiveDocument is product


def test_evaluate_fails_when_the_document_cannot_be_restored():
    from catia_mcp.connection import evaluate

    product = SimpleNamespace(Name="Asm.CATProduct")
    app, _ = _app_switching_to(SimpleNamespace(Name="Arm.CATPart"), product, activate_works=False)
    with pytest.raises(RuntimeError, match="catia_activate_document"):
        evaluate(app, "c", 0, "f", [])


@pytest.mark.parametrize("name", ["", "  ", "*", "Pad.*", "Pad.1,Pad.2"])
def test_element_info_refuses_empty_and_wildcard_names(name):
    from catia_mcp.tools.measurement import MeasurementTools

    tools = MeasurementTools(SimpleNamespace(ensure_connected=lambda: None))
    with pytest.raises(ValueError, match="one element name"):
        tools._get_element_info(name)


def test_rect_pattern_keeps_other_errors():
    from catia_mcp.tools.part_design import PartDesignTools

    def refuse(*args):
        raise RuntimeError("Invalid count")

    part = SimpleNamespace(ShapeFactory=SimpleNamespace(AddNewRectPattern=refuse))
    conn = SimpleNamespace(
        ensure_connected=lambda: None, get_active_part=lambda: part,
        get_active_part_body=lambda: SimpleNamespace(),
    )
    tools = PartDesignTools(conn)
    tools._get_last_shape = lambda name=None: SimpleNamespace(Name="Pocket.1")
    tools._topo_reference = lambda kind, index: f"{kind}.{index}"
    tools._body_volume_mm3 = lambda part, body: 100.0
    with pytest.raises(RuntimeError, match="Invalid count"):
        tools._rect_pattern({
            "dir1_count": 5, "dir1_spacing": 15, "dir1_edge": "Edge.11",
            "dir2_edge": "Edge.3", "dir2_count": 1,
        })


def test_named_element_info_labels_a_solid(monkeypatch):
    import catia_mcp.tools.measurement as measurement

    solid = SimpleNamespace(Volume=1e-6, Area=7e-4)
    monkeypatch.setattr(measurement, "_bound_measurable", lambda m: m)
    tools = measurement.MeasurementTools(SimpleNamespace())
    tools._spa_workbench = lambda: SimpleNamespace(GetMeasurable=lambda ref: solid)
    tools._read_measurable_array = lambda m, method, n: (_ for _ in ()).throw(RuntimeError())
    info = tools.named_element_info("Pad.1", object())
    assert info["kind"] == "solid" and info["volume_mm3"] == 1000.0 and info["area_mm2"] == 700.0


def test_ui_check_reports_dialogs_and_topmost_windows(monkeypatch):
    import catia_mcp.ui_check as ui

    windows = {
        1: ("CATIA V5", "Afx:main", 0, True),
        2: ("Error Cutting Data", "#32770", 0, True),
        3: ("Several editors are opened", "Afx:balloon", ui.win32con.WS_EX_TOPMOST, True),
        4: ("Sketcher", "Afx:toolbar", 0, True),
        5: ("Hidden dialog", "#32770", 0, False),
    }
    children = {2: [("Static", "you cannot delete a sketch that is in edition.")]}
    monkeypatch.setattr(ui.win32gui, "EnumWindows", lambda cb, x: [cb(h, x) for h in windows])
    monkeypatch.setattr(ui.win32process, "GetWindowThreadProcessId", lambda h: (0, 42))
    monkeypatch.setattr(ui.win32gui, "IsWindowVisible", lambda h: windows[h][3])
    monkeypatch.setattr(ui.win32gui, "GetWindowLong", lambda h, i: windows[h][2])
    monkeypatch.setattr(ui.win32gui, "GetClassName",
                        lambda h: windows[h][1] if h in windows else "Static")
    monkeypatch.setattr(ui.win32gui, "GetWindowText", lambda h: windows[h][0] if h in windows
                        else {100: "you cannot delete a sketch that is in edition."}[h])
    monkeypatch.setattr(ui.win32gui, "EnumChildWindows",
                        lambda h, cb, x: [cb(100, x) for _ in children.get(h, [])])
    found = ui.leftover_windows({42})
    assert [w["title"] for w in found] == ["Error Cutting Data", "Several editors are opened"]
    assert "in edition" in found[0]["text"] and found[1]["kind"] == "topmost window"
    assert "Error Cutting Data" in ui.describe(found)
    assert ui.leftover_windows(set()) == []


def test_undo_last_leaves_sketch_edition_before_deleting():
    from catia_mcp.tools.part_design import PartDesignTools

    events = []
    sketch = SimpleNamespace(Name="Sketch.1", CloseEdition=lambda: events.append("close"))
    entry = SimpleNamespace(kind="sketch", name="Sketch.1", obj=sketch)
    created = [entry]
    sel = SimpleNamespace(Clear=lambda: None, Add=lambda o: None,
                          Delete=lambda: events.append("delete"))
    part = SimpleNamespace(Update=lambda: None)
    conn = SimpleNamespace(
        ensure_connected=lambda: None, get_active_part=lambda: part, hso=sel,
        created_in=lambda p: list(created),
        forget_created=lambda p, name: created.remove(entry) if entry in created else None,
        notify_deleted=lambda names: None, refresh_display=lambda: None,
    )
    tools = PartDesignTools(conn)
    tools._find_named = lambda p, name: sketch
    tools._undo_blocker = lambda p, e, t: ""
    import catia_mcp.tools.part_design as pd
    pd.same_com_object, original = (lambda a, b: a is b), pd.same_com_object
    try:
        text = tools._undo_last(1)
    finally:
        pd.same_com_object = original
    assert events == ["close", "delete"] and "Removed sketch 'Sketch.1'" in text
