"""Offline tests for the Faz 3 write workflow (fake COM objects only)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.agent_meta import DESTRUCTIVE_TOOLS, FeatureUpdateError
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools


class Coll:
    def __init__(self, items=None):
        self._items = list(items or [])

    @property
    def Count(self):
        return len(self._items)

    def Item(self, key):
        if isinstance(key, int):
            return self._items[key - 1]
        for item in self._items:
            if item.Name == key:
                return item
        raise KeyError(key)


class Sel:
    def __init__(self, on_delete):
        self.items = []
        self.on_delete = on_delete

    def Clear(self):
        self.items = []

    def Add(self, obj):
        self.items.append(obj)

    def Delete(self):
        self.on_delete(list(self.items))
        self.items = []


def _session():
    """A real connection's registry over a fake part with one body."""
    conn = CATIAConnection()
    body = SimpleNamespace(Name="PartBody", Shapes=Coll(), Sketches=Coll())
    part = SimpleNamespace(
        Bodies=Coll([body]),
        HybridBodies=Coll(),
        Parent=SimpleNamespace(FullName="Part9.CATPart", Name="Part9.CATPart"),
        updates=0,
    )

    def update():
        part.updates += 1

    part.Update = update

    def delete(objs):
        for obj in objs:
            for collection in (body.Shapes, body.Sketches):
                if obj in collection._items:
                    collection._items.remove(obj)
                    # a feature takes the sketch it consumed with it
                    consumed = getattr(obj, "consumes", None)
                    if consumed in body.Sketches._items:
                        body.Sketches._items.remove(consumed)

    conn.app = SimpleNamespace()
    conn.ensure_connected = lambda: None
    conn.get_active_part = lambda: part
    conn.refresh_display = lambda **_: None
    sel = Sel(delete)
    type(conn).hso = property(lambda self: sel)
    return conn, part, body


@pytest.fixture(autouse=True)
def _restore_hso():
    original = CATIAConnection.__dict__.get("hso")
    yield
    if original is not None:
        CATIAConnection.hso = original


def test_undo_removes_this_sessions_creations_newest_first():
    conn, part, body = _session()
    user_pad = SimpleNamespace(Name="Pad.1")  # made by the user: never touched
    sketch = SimpleNamespace(Name="Sketch.2")
    pad = SimpleNamespace(Name="Pad.2", consumes=sketch)
    body.Shapes._items += [user_pad, pad]
    body.Sketches._items.append(sketch)
    conn.record_created(part, sketch, "sketch")
    conn.record_created(part, pad, "feature")

    tools = PartDesignTools(conn)
    text = tools.execute("catia_undo_last", {})
    assert text.startswith("Removed feature 'Pad.2'.") and "Also gone" in text
    assert "Sketch.2" in text and "0 earlier creation" in text
    assert body.Shapes._items == [user_pad] and body.Sketches._items == []
    assert tools.execute("catia_undo_last", {}).startswith("Nothing to undo")
    assert body.Shapes._items == [user_pad]


def test_undo_count_counts_deletions_and_skips_creations_already_gone():
    conn, part, body = _session()
    sketch = SimpleNamespace(Name="Sketch.1")
    pad = SimpleNamespace(Name="Pad.1", consumes=sketch)
    later = SimpleNamespace(Name="Sketch.3")
    body.Shapes._items.append(pad)
    body.Sketches._items += [sketch, later]
    conn.record_created(part, later, "sketch")
    conn.record_created(part, sketch, "sketch")
    conn.record_created(part, pad, "feature", ["Sketch.1"])
    text = PartDesignTools(conn).execute("catia_undo_last", {"count": 2})
    assert "Removed feature 'Pad.1', sketch 'Sketch.3'" in text and "Also gone" in text
    assert body.Sketches._items == [] and conn.created_in(part) == []


def test_undo_never_deletes_a_user_object_with_the_same_name():
    conn, part, body = _session()
    class Obj:  # COM identity: equal only to itself, like a CATIA object
        def __init__(self, name):
            self.Name = name

    mine = Obj("Pad.1")
    conn.record_created(part, mine, "feature")
    users = Obj("Pad.1")  # same name, another object
    body.Shapes._items.append(users)
    text = PartDesignTools(conn).execute("catia_undo_last", {})
    assert "Nothing deleted" in text and body.Shapes._items == [users]


def test_undo_refuses_to_take_a_users_input_or_later_feature():
    conn, part, body = _session()
    users_sketch = SimpleNamespace(Name="Sketch.1")
    pad = SimpleNamespace(Name="Pad.1", consumes=users_sketch)
    body.Sketches._items.append(users_sketch)
    body.Shapes._items.append(pad)
    conn.record_created(part, pad, "feature", ["Sketch.1"])
    text = PartDesignTools(conn).execute("catia_undo_last", {})
    assert "would also delete 'Sketch.1'" in text and body.Shapes._items == [pad]

    conn2, part2, body2 = _session()
    mine = SimpleNamespace(Name="Pad.1")
    users_fillet = SimpleNamespace(Name="EdgeFillet.1")
    body2.Shapes._items += [mine, users_fillet]
    conn2.record_created(part2, mine, "feature")
    text = PartDesignTools(conn2).execute("catia_undo_last", {})
    assert "'EdgeFillet.1', made outside this session, comes after it" in text
    assert body2.Shapes._items == [mine, users_fillet]


def test_undo_stops_cleanly_when_catia_refuses_a_delete():
    conn, part, body = _session()
    a, b = SimpleNamespace(Name="Pad.1"), SimpleNamespace(Name="Pad.2")
    body.Shapes._items += [a, b]
    conn.record_created(part, a, "feature")
    conn.record_created(part, b, "feature")
    real = conn.hso.on_delete

    def refuse_pad1(objs):
        if objs[0] is a:
            raise RuntimeError("locked")
        real(objs)

    conn.hso.on_delete = refuse_pad1
    text = PartDesignTools(conn).execute("catia_undo_last", {"count": 2})
    assert "Removed feature 'Pad.2'" in text and "CATIA refused to delete it" in text
    assert [e.name for e in conn.created_in(part)] == ["Pad.1"] and part.updates == 1


def test_registry_is_cleared_on_reset_and_document_close():
    conn, part, body = _session()
    conn.record_created(part, SimpleNamespace(Name="Pad.1"), "feature")
    conn.forget_document("Part9.CATPart")
    assert conn.session_created == []
    conn.record_created(part, SimpleNamespace(Name="Pad.1"), "feature")
    conn._notify_reset()
    assert conn.session_created == []


def test_undo_drops_the_sketcher_handle_of_a_deleted_sketch():
    conn, part, body = _session()
    sketcher = SketcherTools(conn)
    sketch = SimpleNamespace(Name="Sketch.4")
    body.Sketches._items.append(sketch)
    sketcher._active_sketch = sketch
    conn.last_closed_sketch = ("Part9.CATPart", "Sketch.4", 1)
    conn.record_created(part, sketch, "sketch")
    PartDesignTools(conn).execute("catia_undo_last", {})
    assert sketcher._active_sketch is None and conn.last_closed_sketch is None


def test_undo_only_sees_the_active_document():
    conn, part, body = _session()
    other = SimpleNamespace(Parent=SimpleNamespace(FullName="Other.CATPart"))
    conn.record_created(other, SimpleNamespace(Name="Pad.7"), "feature")
    assert PartDesignTools(conn).execute("catia_undo_last", {}).startswith("Nothing to undo")
    assert conn.session_created  # the other document's entry is kept


def test_undo_reports_a_broken_update():
    conn, part, body = _session()
    pad = SimpleNamespace(Name="Pad.1")
    body.Shapes._items.append(pad)
    conn.record_created(part, pad, "feature")

    def broken():
        raise RuntimeError("E_FAIL")

    part.Update = broken
    with pytest.raises(FeatureUpdateError, match="Removed feature 'Pad.1'"):
        PartDesignTools(conn).execute("catia_undo_last", {})


def test_undo_is_destructive():
    assert "catia_undo_last" in DESTRUCTIVE_TOOLS


def _feature_tools(monkeypatch, volumes):
    conn, part, body = _session()
    part.UpdateObject = lambda feature: None
    part.IsUpToDate = lambda obj: obj is not part  # pending full update after UpdateObject
    part.ShapeFactory = SimpleNamespace(
        AddNewRib=lambda p, c: SimpleNamespace(Name="Rib.1", via=(p, c)),
        AddNewSlot=lambda p, c: SimpleNamespace(Name="Slot.1", via=(p, c)),
    )
    profile = SimpleNamespace(Name="Sketch.2")
    curve = SimpleNamespace(Name="Sketch.3")
    body.Sketches._items += [profile, curve]
    tools = PartDesignTools(conn)
    readings = iter(volumes)
    monkeypatch.setattr(tools, "_body_volume_mm3", lambda part, body: next(readings))
    monkeypatch.setattr(tools, "_get_last_sketch", lambda name: body.Sketches.Item(name))
    monkeypatch.setattr(
        "catia_mcp.tools.part_design._force_solid_inwork", lambda part, sketch: body
    )
    monkeypatch.setattr(
        "catia_mcp.tools.part_design.com_type_name", lambda app, obj: obj.Name.split(".")[0]
    )
    return tools, conn, part, body


def test_rib_answers_with_the_result_block_and_is_undoable(monkeypatch):
    # before, volume note, block 'after'
    tools, conn, part, body = _feature_tools(monkeypatch, [1000.0, 1376.99, 1376.99])
    result = tools.execute(
        "catia_rib", {"profile_sketch": "Sketch.2", "center_curve_sketch": "Sketch.3"}
    )
    assert result["ok"] is True and result["code"] == "OK"
    assert result["data"]["created"] == "Rib.1" and result["data"]["type"] == "Rib"
    assert result["data"]["volume_mm3"] == {"before": 1000.0, "after": 1376.99}
    assert "Rib 'Rib.1' created" in result["message"]
    entry = conn.created_in(part)[-1]
    assert (entry.name, entry.kind, entry.consumes) == ("Rib.1", "feature", ("Sketch.2", "Sketch.3"))
    assert result["data"]["no_effect"] is False and result["data"]["update_ok"] is True
    assert part.updates == 1  # the full update that clears the pending mark


def test_slot_that_removes_nothing_is_taken_out(monkeypatch):
    tools, conn, part, body = _feature_tools(monkeypatch, [1000.0, 1000.0, 1000.0, 1000.0])
    removed = []
    monkeypatch.setattr(
        tools, "_remove_created_feature",
        lambda part, feature, body, sketch: removed.append(feature.Name) or "Removed.",
    )
    text = tools.execute(
        "catia_slot", {"profile_sketch": "Sketch.2", "center_curve_sketch": "Sketch.3"}
    )
    assert isinstance(text, str) and text.startswith("FEATURE_NO_EFFECT")
    assert removed == ["Slot.1"] and conn.created_in(part) == []


def test_rib_needs_two_different_sketches(monkeypatch):
    tools, *_ = _feature_tools(monkeypatch, [])
    with pytest.raises(ValueError, match="two different sketches"):
        tools.execute("catia_rib", {"profile_sketch": "Sketch.2", "center_curve_sketch": "Sketch.2"})


# ── sketcher ──────────────────────────────────────────────────


class Point2D:
    def __init__(self, owner, end):
        self.Name = f"{owner}.{end}"


class Line2D:
    def __init__(self, name):
        self.Name = name
        self.StartPoint = Point2D(name, "start")
        self.EndPoint = Point2D(name, "end")


def _open_sketch_tools():
    geometry = Coll([SimpleNamespace(Name="AbsoluteAxis")])
    added = []
    constraints = SimpleNamespace(AddBiEltCst=lambda kind, a, b: added.append((kind, a, b)))
    sketch = SimpleNamespace(Name="Sketch.1", GeometricElements=geometry, Constraints=constraints)

    def create_line(*coords):
        line = Line2D(f"Line.{geometry.Count}")
        geometry._items.append(line)
        return line

    tools = SketcherTools(SimpleNamespace())
    tools._active_sketch = sketch
    tools._active_factory = SimpleNamespace(CreateLine=create_line)
    tools._sketch_part = SimpleNamespace(CreateReferenceFromObject=lambda obj: obj.Name)
    return tools, added


def test_rectangle_reports_indices_and_ties_the_corners():
    tools, added = _open_sketch_tools()
    text = tools.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 40, "y2": 20})
    assert "'Line.1' (geometry_index 2)" in text and "'Line.4' (geometry_index 5)" in text
    assert "Corners tied by 4 coincidence constraints" in text
    assert added == [
        (2, "Line.1.end", "Line.2.start"),
        (2, "Line.2.end", "Line.3.start"),
        (2, "Line.3.end", "Line.4.start"),
        (2, "Line.4.end", "Line.1.start"),
    ]


def test_sketch_on_a_face_goes_into_the_body(monkeypatch):
    body = SimpleNamespace(Name="PartBody")
    made = []

    class Sketches:
        def Add(self, ref):
            made.append((ref, part.InWorkObject))
            return SimpleNamespace(
                Name="Sketch.5", OpenEdition=lambda: SimpleNamespace(), Parent=SimpleNamespace(Count=5)
            )

    body.Sketches = Sketches()
    part = SimpleNamespace(OriginElements=SimpleNamespace(), InWorkObject="GSD plane")
    records = []
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        get_active_part=lambda: part,
        get_active_part_body=lambda: body,
        record_created=lambda part, obj, kind: records.append((obj.Name, kind)),
    )
    from catia_mcp.tools.measurement import MeasurementTools

    monkeypatch.setattr(MeasurementTools, "_resolve_reference", lambda self, part, name: f"ref:{name}")
    text = SketcherTools(conn).execute("catia_create_sketch", {"plane": "Face.3"})
    assert made == [("ref:Face.3", body)]  # in the body, not after the GSD plane
    assert "'Face.3'" in text and records == [("Sketch.5", "sketch")]


def test_unknown_plane_is_an_invalid_argument(monkeypatch):
    body = SimpleNamespace(Name="PartBody")
    part = SimpleNamespace(OriginElements=SimpleNamespace())
    conn = SimpleNamespace(
        ensure_connected=lambda: None, get_active_part=lambda: part, get_active_part_body=lambda: body
    )
    from catia_mcp.tools.measurement import MeasurementTools

    def missing(self, part, name):
        raise RuntimeError("not found")

    monkeypatch.setattr(MeasurementTools, "_resolve_reference", missing)
    with pytest.raises(ValueError, match="Unknown plane 'Plane.9'"):
        SketcherTools(conn).execute("catia_create_sketch", {"plane": "Plane.9"})


def test_close_names_conflicting_constraints():
    bad = SimpleNamespace(Name="Length.2", Status=1)
    good = SimpleNamespace(Name="Length.1", Status=0)
    sketch = SimpleNamespace(
        Name="Sketch.1", Constraints=Coll([good, bad]), CloseEdition=lambda: None
    )

    def update_object(obj):
        raise RuntimeError("The method UpdateObject failed")

    owner = SimpleNamespace(UpdateObject=update_object)
    tools = SketcherTools(SimpleNamespace(refresh_display=lambda **_: None))
    tools._active_sketch = sketch
    tools._sketch_part = owner
    with pytest.raises(RuntimeError, match="Constraints not satisfied: Length.2"):
        tools.execute("catia_close_sketch", {})
    assert tools._active_sketch is None
