"""Offline tests for the Faz 1 correctness fixes (fake COM objects only)."""

from __future__ import annotations

import json
import math
from types import SimpleNamespace

import pytest

from catia_mcp.agent_meta import FeatureUpdateError, classify_error
from catia_mcp.connection import CATIAConnection, com_type_name
from catia_mcp.tools.assembly import AssemblyTools, move_components, rotation_matrix
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.export import ExportTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools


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


class Sel:
    def __init__(self, on_delete=None):
        self.items = []
        self.deleted = []
        self.on_delete = on_delete

    def Clear(self):
        self.items = []

    def Add(self, obj):
        self.items.append(obj)

    def Delete(self):
        self.deleted.extend(self.items)
        if self.on_delete:
            self.on_delete(self.items)
        self.items = []


def _conn(**kw):
    base = dict(
        ensure_connected=lambda: None,
        refresh_display=lambda **_: None,
        record_created=lambda *a: None,
        hso=Sel(),
        app=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


# ── shared update: failure removes the feature and is UPDATE_FAILED ──────


def _failing_part(update_raises=True, up_to_date=False):
    def update_object(feature):
        raise RuntimeError("E_FAIL")

    def update():
        if update_raises:
            raise RuntimeError("E_FAIL again")

    return SimpleNamespace(
        UpdateObject=update_object,
        Update=update,
        IsUpToDate=lambda feature: up_to_date,
    )


def test_update_created_removes_failed_feature_and_raises_update_failed():
    sel = Sel()
    tools = PartDesignTools(_conn(hso=sel))
    feature = SimpleNamespace(Name="Fillet.1")
    with pytest.raises(FeatureUpdateError) as info:
        tools._update_created(_failing_part(), feature, "the fillet")
    assert sel.deleted == [feature]
    assert "Fillet.1" in str(info.value) and "removed" in str(info.value)
    assert classify_error(info.value, "catia_fillet")[0] == "UPDATE_FAILED"


def test_update_created_keeps_boolean_but_still_fails():
    sel = Sel()
    tools = PartDesignTools(_conn(hso=sel))
    feature = SimpleNamespace(Name="Add.1")
    with pytest.raises(FeatureUpdateError, match="stays in the tree"):
        tools._update_created(_failing_part(), feature, "Boolean Add", removable=False)
    assert sel.deleted == []


def test_update_created_accepts_part_update_fallback_when_up_to_date():
    tools = PartDesignTools(_conn())
    part = _failing_part(update_raises=False, up_to_date=True)
    assert tools._update_created(part, SimpleNamespace(Name="Shaft.1"), "the shaft") == ""


def test_update_created_rejects_fallback_that_leaves_feature_stale():
    tools = PartDesignTools(_conn())
    part = _failing_part(update_raises=False, up_to_date=False)
    with pytest.raises(FeatureUpdateError):
        tools._update_created(part, SimpleNamespace(Name="Shaft.1"), "the shaft")


def test_volume_note_flags_no_effect_and_reports_delta():
    tools = PartDesignTools(_conn())
    tools._body_volume_mm3 = lambda part, body: 1000.0
    assert "FEATURE_NO_EFFECT" in tools._volume_note(None, object(), 1000.0)
    assert "+500.0" in tools._volume_note(None, object(), 500.0)
    assert tools._volume_note(None, None, 1.0) == ""


def test_update_created_reframes_only_for_the_first_solid():
    calls = []
    tools = PartDesignTools(_conn(refresh_display=lambda **kw: calls.append(kw)))
    tools._body_volume_mm3 = lambda part, body: 10.0
    part = SimpleNamespace(UpdateObject=lambda f: None)
    tools._update_created(part, SimpleNamespace(Name="Pad.1"), "the pad", body=object(), before=0.0)
    tools._update_created(part, SimpleNamespace(Name="Pad.2"), "the pad", body=object(), before=5.0)
    assert calls == [{"reframe": True}, {"reframe": False}]


# ── last closed sketch instead of a stale Sketches.Item(Count) ───────────


def _sketch_body(names):
    body = SimpleNamespace(Name="PartBody")
    body.Sketches = Coll([SimpleNamespace(Name=n) for n in names], name="Sketches", parent=body)
    return body


def _part_tools(body, last=None):
    part = SimpleNamespace(Parent=SimpleNamespace(Name="Part9.CATPart"))
    conn = _conn(
        get_active_part=lambda: part,
        get_active_part_body=lambda: body,
        last_closed_sketch=last,
    )
    return PartDesignTools(conn)


def test_last_sketch_prefers_the_sketch_closed_last():
    body = _sketch_body(["Sketch.1", "Sketch.3", "Sketch.2"])  # reordered collection
    tools = _part_tools(body, ("Part9.CATPart", "Sketch.3", 3))
    assert tools._get_last_sketch(None).Name == "Sketch.3"


def test_last_sketch_falls_back_when_a_newer_sketch_was_made_by_hand():
    body = _sketch_body(["Sketch.1", "Sketch.2", "Sketch.3"])
    tools = _part_tools(body, ("Part9.CATPart", "Sketch.1", 2))
    assert tools._get_last_sketch(None).Name == "Sketch.3"


def test_last_sketch_ignores_another_document():
    body = _sketch_body(["Sketch.1", "Sketch.2"])
    tools = _part_tools(body, ("Other.CATPart", "Sketch.1", 2))
    assert tools._get_last_sketch(None).Name == "Sketch.2"


def test_close_sketch_records_document_name_and_count():
    sketches = Coll(name="Sketches")
    sketch = SimpleNamespace(Name="Sketch.4", Parent=sketches, CloseEdition=lambda: None)
    sketches._items = [SimpleNamespace(Name="Sketch.1"), sketch]
    part = SimpleNamespace(Parent=SimpleNamespace(Name="Part9.CATPart"), UpdateObject=lambda s: None)
    conn = _conn(get_active_part=lambda: part)
    tools = SketcherTools(conn)
    tools._active_sketch = sketch
    tools._active_factory = object()
    tools._sketch_part = part
    out = tools._close_sketch()
    assert "Sketch.4" in out
    assert conn.last_closed_sketch == ("Part9.CATPart", "Sketch.4", 2)


def test_create_sketch_retry_deletes_the_empty_first_try():
    sel = Sel()
    made = []

    class Sketch:
        def __init__(self, n):
            self.Name = f"Sketch.{n}"
            self.opened = 0

        def OpenEdition(self):
            return None if self.Name == "Sketch.1" else "factory"

        def CloseEdition(self):
            pass

    def add(ref):
        sk = Sketch(len(made) + 1)
        made.append(sk)
        return sk

    body = SimpleNamespace(Sketches=SimpleNamespace(Add=add))
    origin = SimpleNamespace(PlaneXY="xy")
    part = SimpleNamespace(OriginElements=origin, CreateReferenceFromObject=lambda o: o)
    conn = _conn(hso=sel, get_active_part=lambda: part, get_active_part_body=lambda: body)
    out = SketcherTools(conn)._create_sketch("xy")
    assert sel.deleted == [made[0]]
    assert "Sketch.2" in out


# ── type names through VBScript TypeName ─────────────────────────────────


def test_com_type_name_uses_evaluate_and_degrades_to_unknown():
    app = SimpleNamespace(SystemService=SimpleNamespace(Evaluate=lambda *a: "Pad"))
    assert com_type_name(app, object()) == "Pad"
    assert com_type_name(None, object()) == "unknown"

    def boom(*a):
        raise RuntimeError("no")

    assert com_type_name(SimpleNamespace(SystemService=SimpleNamespace(Evaluate=boom)), 1) == "unknown"


def test_list_features_reports_type_names():
    app = SimpleNamespace(SystemService=SimpleNamespace(Evaluate=lambda *a: "Pocket"))
    body = SimpleNamespace(Shapes=Coll([SimpleNamespace(Name="Pocket.1")]))
    tools = PartDesignTools(_conn(app=app, get_active_part_body=lambda: body))
    assert json.loads(tools._list_features())[0]["type"] == "Pocket"


# ── document naming and info ─────────────────────────────────────────────


def _documents_with(doc):
    return SimpleNamespace(Add=lambda kind: doc)


def test_new_part_sets_part_number_and_reads_it_back():
    doc = SimpleNamespace(Name="Part1.CATPart")

    class Product:
        _pn = "Part1"

        @property
        def PartNumber(self):
            return self._pn

        @PartNumber.setter
        def PartNumber(self, value):  # CATIA renames the document too
            self._pn = value
            doc.Name = f"{value}.CATPart"

    doc.Product = Product()
    out = DocumentTools(_conn(documents=_documents_with(doc)))._new_part("Bracket")
    assert "'Bracket.CATPart'" in out and "not applied" not in out
    assert DocumentTools(_conn())._name_new_document(doc, None) == ""


def test_new_part_reports_a_name_catia_did_not_apply():
    class StubbornProduct:
        @property
        def PartNumber(self):
            return "Part1"

        @PartNumber.setter
        def PartNumber(self, value):
            pass

    doc = SimpleNamespace(Name="Part1.CATPart", Product=StubbornProduct())
    conn = _conn(documents=_documents_with(doc))
    out = DocumentTools(conn)._new_part("Bracket")
    assert "not applied" in out and "'Part1'" in out


def test_active_document_info_does_not_swallow_errors():
    class BrokenPart:
        Name = "Part1"

        @property
        def Bodies(self):
            raise RuntimeError("COM broke")

    doc = SimpleNamespace(
        Name="Part1.CATPart", Path="", FullName="Part1.CATPart",
        Part=BrokenPart(), Product=SimpleNamespace(PartNumber="Part1"),
    )
    tools = DocumentTools(_conn(active_document=doc))
    with pytest.raises(RuntimeError, match="COM broke"):
        tools._get_active_document_info()


def test_active_document_info_for_drawing():
    doc = SimpleNamespace(
        Name="Drawing1.CATDrawing", Path="", Sheets=Coll([SimpleNamespace(Name="Sheet.1")])
    )
    info = json.loads(DocumentTools(_conn(active_document=doc))._get_active_document_info())
    assert info["type"] == "CATDrawing" and info["sheets"] == ["Sheet.1"] and info["path"] == "unsaved"


# ── assembly: position, move, new part, add component ────────────────────


def test_move_components_is_column_major_like_catia():
    # field run: this array turned (10,20,30) into (-20,10,30)
    assert move_components(0, 0, 0, 0, 0, 90) == [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0, 0, 0]
    assert move_components(1, 2, 3, 0, 0, 0)[9:] == [1.0, 2.0, 3.0]
    r = rotation_matrix(30, 45, 60)
    for i in range(3):  # orthonormal
        for j in range(3):
            dot = sum(r[k][i] * r[k][j] for k in range(3))
            assert math.isclose(dot, 1.0 if i == j else 0.0, abs_tol=1e-12)


def _assembly(components, evaluate=None, docs=None):
    product = SimpleNamespace(Products=components)
    app = SimpleNamespace(SystemService=SimpleNamespace(Evaluate=evaluate or (lambda *a: [0.0] * 12)))
    conn = _conn(app=app, get_active_product=lambda: product, documents=docs or Coll())
    return AssemblyTools(conn), product


def test_move_component_applies_relative_move_and_reports_position():
    applied = []
    comp = SimpleNamespace(Name="A.1", Move=SimpleNamespace(Apply=applied.append))
    position = [0, 1, 0, -1, 0, 0, 0, 0, 1, -20, 10, 30]
    tools, _ = _assembly(Coll([comp]), evaluate=lambda *a: position)
    out = tools._move_component({"component_name": "A.1", "rz": 90})
    assert applied == [move_components(0, 0, 0, 0, 0, 90)]
    assert '"x": -20.0' in out


def test_move_component_unknown_name_is_invalid_argument():
    tools, _ = _assembly(Coll([]))
    with pytest.raises(ValueError, match="catia_list_components"):
        tools._move_component({"component_name": "Nope"})


def test_list_components_reads_position_through_evaluate():
    comp = SimpleNamespace(Name="A.1", PartNumber="A")
    tools, _ = _assembly(Coll([comp]), evaluate=lambda *a: [1, 0, 0, 0, 1, 0, 0, 0, 1, 5, 6, 7])
    data = json.loads(tools._list_components())
    assert data[0]["position"]["origin"] == {"x": 5.0, "y": 6.0, "z": 7.0}
    assert data[0]["position"]["z_axis"] == [0.0, 0.0, 1.0]


def test_add_new_part_uses_add_new_component_with_a_free_part_number():
    calls = []

    class Products(Coll):
        def AddNewComponent(self, kind, pn):
            calls.append((kind, pn))
            comp = SimpleNamespace(Name=f"{pn}.1", PartNumber=pn)
            self._items.append(comp)
            return comp

    docs = Coll([SimpleNamespace(Name="Part.CATPart"), SimpleNamespace(Name="Product1.CATProduct")])
    tools, _ = _assembly(Products(), docs=docs)
    out = tools._add_new_part(None)
    assert calls == [("Part", "Part2")]
    assert "Part2.1" in out


def test_add_component_checks_file_and_count(tmp_path):
    tools, _ = _assembly(Coll())
    with pytest.raises(FileNotFoundError):
        tools._add_component(str(tmp_path / "missing.CATPart"))

    target = tmp_path / "x.CATPart"
    target.write_bytes(b"x")

    class Products(Coll):
        def AddComponentsFromFiles(self, files, mode):
            pass  # CATIA silently adds nothing

    tools, _ = _assembly(Products())
    with pytest.raises(RuntimeError, match="did not add"):
        tools._add_component(str(target))


def test_get_active_product_rejects_a_part_document():
    conn = CATIAConnection()
    doc = SimpleNamespace(Name="Part1.CATPart", Product=object())
    conn.__class__ = type("C", (CATIAConnection,), {"active_document": property(lambda s: doc)})
    with pytest.raises(RuntimeError, match="not a Product"):
        conn.get_active_product()


# ── active body memory ───────────────────────────────────────────────────


def test_active_body_is_remembered_when_in_work_moves_to_a_geoset():
    body1 = SimpleNamespace(Name="PartBody", Shapes=Coll(), Sketches=Coll())
    body2 = SimpleNamespace(Name="Body.2", Shapes=Coll(), Sketches=Coll())
    geoset = SimpleNamespace(Name="Geometrical Set.1", Parent=None)
    doc = SimpleNamespace(FullName="Part1.CATPart")
    part = SimpleNamespace(
        MainBody=body1, Bodies=Coll([body1, body2]), InWorkObject=body2, Parent=doc
    )
    conn = CATIAConnection()
    conn.get_active_part = lambda: part  # type: ignore[method-assign]
    assert conn.get_active_part_body() is body2
    part.InWorkObject = geoset  # any GSD tool does this
    assert conn.get_active_part_body() is body2
    other = SimpleNamespace(
        MainBody=body1, Bodies=Coll([body1, body2]), InWorkObject=geoset,
        Parent=SimpleNamespace(FullName="Part2.CATPart"),
    )
    conn.get_active_part = lambda: other  # type: ignore[method-assign]
    assert conn.get_active_part_body() is body1


# ── set_parameter restores the old value ─────────────────────────────────


def test_set_parameter_restores_old_value_when_update_fails():
    param = SimpleNamespace(Name="Length", Value=10.0)
    state = {"fail": True}

    def update():
        if state["fail"] and param.Value == 99.0:
            raise RuntimeError("cannot rebuild")

    part = SimpleNamespace(Parameters=Coll([param]), Update=update)
    tools = MeasurementTools(_conn(get_active_part=lambda: part))
    with pytest.raises(FeatureUpdateError, match="restored"):
        tools._set_parameter("Length", 99.0)
    assert param.Value == 10.0
    with pytest.raises(ValueError, match="catia_get_parameters"):
        tools._set_parameter("Nope", 1.0)


# ── views: Z up, perpendicular up vectors ────────────────────────────────


def test_set_view_uses_z_up_and_perpendicular_up_vectors():
    seen = {}
    vp = SimpleNamespace(
        PutSightDirection=lambda v: seen.__setitem__("sight", v),
        PutUpDirection=lambda v: seen.__setitem__("up", v),
    )
    viewer = SimpleNamespace(Viewpoint3D=vp, Reframe=lambda: None)
    conn = _conn(active_window=SimpleNamespace(ActiveViewer=viewer))
    tools = ExportTools(conn)
    for view in ("front", "back", "top", "bottom", "left", "right", "isometric"):
        tools._set_view(view)
        assert sum(a * b for a, b in zip(seen["sight"], seen["up"])) == 0, view
    expected = {
        "front": ([0, 1, 0], [0, 0, 1]),
        "back": ([0, -1, 0], [0, 0, 1]),
        "top": ([0, 0, -1], [0, 1, 0]),
        "bottom": ([0, 0, 1], [0, -1, 0]),
        "left": ([1, 0, 0], [0, 0, 1]),
        "right": ([-1, 0, 0], [0, 0, 1]),
        "isometric": ([-1, -1, -1], [-1, -1, 2]),
    }
    for view, (sight, up) in expected.items():
        tools._set_view(view)
        assert seen == {"sight": sight, "up": up}, view


def test_refresh_display_redraws_without_reframing_by_default():
    calls = []
    viewer = SimpleNamespace(Update=lambda: calls.append("update"), Reframe=lambda: calls.append("reframe"))
    conn = CATIAConnection()
    conn.__class__ = type(
        "C", (CATIAConnection,),
        {"active_window": property(lambda s: SimpleNamespace(ActiveViewer=viewer))},
    )
    conn.refresh_display()
    conn.refresh_display(reframe=True)
    assert calls == ["update", "reframe"]


# ── circular pattern around an origin axis ───────────────────────────────


def test_circ_pattern_at_origin_uses_plane_reference_even_with_geosets():
    pattern_calls = []
    feature = SimpleNamespace(Name="Pad.2")
    body = SimpleNamespace(Name="PartBody", Shapes=Coll([feature]))
    origin = SimpleNamespace(PlaneXY="XY", PlaneYZ="YZ", PlaneZX="ZX")

    class SF:
        def AddNewCircPattern(self, *args):
            pattern_calls.append(args)
            return SimpleNamespace(Name="CircPattern.1")

    part = SimpleNamespace(
        ShapeFactory=SF(),
        HybridBodies=Coll([SimpleNamespace(Name="Geometrical Set.1")]),
        OriginElements=origin,
        CreateReferenceFromObject=lambda o: ("ref", o),
        UpdateObject=lambda f: None,
    )
    conn = _conn(get_active_part=lambda: part, get_active_part_body=lambda: body)
    tools = PartDesignTools(conn)
    tools._mint_axis_reference = lambda *a: pytest.fail("no donor document for an origin axis")
    out = tools._circ_pattern({"count": 4, "axis": "x"})
    assert "CircPattern.1" in out
    args = pattern_calls[0]
    assert args[7] == ("ref", "YZ") and args[8] == ("ref", "YZ")


def test_circ_pattern_off_origin_still_refuses_geosets():
    feature = SimpleNamespace(Name="Pad.2")
    body = SimpleNamespace(Name="PartBody", Shapes=Coll([feature]))
    part = SimpleNamespace(HybridBodies=Coll([object()]), ShapeFactory=None)
    conn = _conn(get_active_part=lambda: part, get_active_part_body=lambda: body)
    with pytest.raises(RuntimeError, match="center"):
        PartDesignTools(conn)._circ_pattern({"count": 4, "center": [10, 0, 0]})


# ── spline closing ───────────────────────────────────────────────────────


def test_closed_spline_adds_closing_line_and_says_so():
    lines = []
    factory = SimpleNamespace(
        CreatePoint=lambda x, y: (x, y),
        CreateSpline=lambda pts: SimpleNamespace(Name="Spline.1"),
        CreateLine=lambda *a: lines.append(a),
    )
    tools = SketcherTools(_conn())
    tools._active_sketch = object()
    tools._active_factory = factory
    out = tools._draw_spline([[0, 0], [10, 5], [5, 10]], closed=True)
    assert lines == [(5, 10, 0, 0)]
    assert "straight line" in out and "Spline.1" in out
    with pytest.raises(ValueError):
        tools._draw_spline([[0, 0], [1, 1]], closed=True)


# ── an empty body is never measured (V5R20 then fails on it for good) ────


def test_empty_body_volume_is_zero_without_measuring():
    def no_measure(obj):
        pytest.fail("an empty body must not be measured")

    part = SimpleNamespace(CreateReferenceFromObject=no_measure, Parent=None)
    body = SimpleNamespace(Name="PartBody", Shapes=Coll())
    assert PartDesignTools(_conn())._body_volume_mm3(part, body) == 0.0


def test_inertia_refuses_an_empty_body():
    def no_measure(obj):
        pytest.fail("an empty body must not be measured")

    part = SimpleNamespace(CreateReferenceFromObject=no_measure)
    body = SimpleNamespace(Name="PartBody", Shapes=Coll())
    tools = MeasurementTools(_conn(get_active_part=lambda: part, get_active_part_body=lambda: body))
    tools._spa_workbench = lambda: SimpleNamespace(GetMeasurable=no_measure)
    with pytest.raises(ValueError, match="no solid yet"):
        tools._get_inertia()


# ── failure branches found in review ─────────────────────────────────────


def test_rebuild_keeps_a_computed_feature_when_another_one_is_broken():
    sel = Sel()

    def update_object(feature):
        raise RuntimeError("E_FAIL")

    def update():
        raise RuntimeError("Pad.1 is in error")

    part = SimpleNamespace(UpdateObject=update_object, Update=update, IsUpToDate=lambda f: True)
    tools = PartDesignTools(_conn(hso=sel))
    note = tools._rebuild_created(part, SimpleNamespace(Name="Fillet.2"), "the fillet")
    assert "another feature is in error" in note and sel.deleted == []


def test_safe_update_says_so_when_the_broken_feature_cannot_be_removed():
    class StuckSel(Sel):
        def Delete(self):
            raise RuntimeError("locked")

    part = SimpleNamespace(UpdateObject=lambda f: (_ for _ in ()).throw(RuntimeError("E_FAIL")))
    tools = PartDesignTools(_conn(hso=StuckSel()))
    with pytest.raises(FeatureUpdateError, match="could not be removed"):
        tools._safe_update(part, SimpleNamespace(Name="RectPattern.1"))


def test_move_component_never_fails_after_the_move_was_applied():
    applied = []
    comp = SimpleNamespace(Name="A.1", PartNumber="A", Move=SimpleNamespace(Apply=applied.append))

    def broken(*a):
        raise RuntimeError("Evaluate failed")

    tools, _ = _assembly(Coll([comp]), evaluate=broken)
    out = tools._move_component({"component_name": "A.1", "tx": 5})
    assert len(applied) == 1 and "unavailable" in out
    listed = json.loads(tools._list_components())
    assert listed[0]["position"].startswith("unavailable")


def test_create_sketch_failed_retry_leaves_no_dead_handle():
    class Sketch:
        Name = "Sketch.1"

        def OpenEdition(self):
            return None

        def CloseEdition(self):
            pass

    body = SimpleNamespace(Sketches=SimpleNamespace(Add=lambda ref: Sketch()))
    part = SimpleNamespace(
        OriginElements=SimpleNamespace(PlaneXY="xy"), CreateReferenceFromObject=lambda o: o
    )
    conn = _conn(get_active_part=lambda: part, get_active_part_body=lambda: body)
    tools = SketcherTools(conn)
    with pytest.raises(RuntimeError, match="twice"):
        tools._create_sketch("xy")
    assert tools._active_sketch is None
