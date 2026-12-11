"""Open-path restriction, removal of a no-effect pocket, and the read-only
element info tool. COM-free (fake objects)."""

import json
import os
from types import SimpleNamespace

import pytest

from catia_mcp.server import READ_ONLY_TOOLS
from catia_mcp.tools import document, measurement
from catia_mcp.tools.document import ALLOWED_ROOTS_ENV, DocumentTools, check_open_path
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools

# --- 1. open path restriction ------------------------------------------------


@pytest.fixture
def roots(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    (allowed / "sub").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    monkeypatch.setenv(ALLOWED_ROOTS_ENV, str(allowed))
    return tmp_path


def test_read_only_without_roots_refuses(monkeypatch):
    monkeypatch.delenv(ALLOWED_ROOTS_ENV, raising=False)
    with pytest.raises(PermissionError, match=ALLOWED_ROOTS_ENV):
        check_open_path(r"C:\any\part.CATPart", read_only=True)


def test_full_mode_without_roots_keeps_old_behaviour(monkeypatch):
    monkeypatch.delenv(ALLOWED_ROOTS_ENV, raising=False)
    assert check_open_path(r"C:\any\part.CATPart", read_only=False) == r"C:\any\part.CATPart"


def test_inside_root_is_allowed(roots):
    p = roots / "allowed" / "sub" / "a.CATPart"
    assert check_open_path(str(p), read_only=True) == os.path.normcase(os.path.realpath(p))


def test_dotdot_escape_is_refused(roots):
    p = str(roots / "allowed" / ".." / "other" / "a.CATPart")
    with pytest.raises(PermissionError, match="outside"):
        check_open_path(p, read_only=True)


def test_prefix_sibling_is_refused(roots):
    # 'allowed2' shares the 'allowed' prefix but is not inside it.
    (roots / "allowed2").mkdir()
    with pytest.raises(PermissionError, match="outside"):
        check_open_path(str(roots / "allowed2" / "a.CATPart"), read_only=True)


def test_relative_path_is_refused(roots):
    with pytest.raises(PermissionError, match="absolute"):
        check_open_path("a.CATPart", read_only=True)


def test_unc_path_is_refused_with_local_root(roots):
    with pytest.raises(PermissionError, match="outside"):
        check_open_path(r"\\server\share\a.CATPart", read_only=True)


def test_case_insensitive_on_windows(roots):
    if os.name != "nt":
        pytest.skip("Windows path semantics")
    p = str(roots / "ALLOWED" / "sub" / "a.CATPart")
    assert check_open_path(p, read_only=True)


def test_link_out_of_root_is_refused(roots):
    link = roots / "allowed" / "link"
    try:
        os.symlink(roots / "other", link, target_is_directory=True)
    except (OSError, NotImplementedError):
        if os.name != "nt":
            pytest.skip("symlinks unavailable")
        import subprocess

        r = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(roots / "other")],
            capture_output=True,
        )
        if r.returncode != 0:
            pytest.skip("junctions unavailable")
    with pytest.raises(PermissionError, match="outside"):
        check_open_path(str(link / "a.CATPart"), read_only=True)


def test_open_document_checks_before_touching_catia(monkeypatch):
    monkeypatch.delenv(ALLOWED_ROOTS_ENV, raising=False)
    conn = SimpleNamespace(ensure_connected=lambda: pytest.fail("CATIA touched"))
    tools = DocumentTools(conn, read_only=True)
    with pytest.raises(PermissionError):
        tools._open_document(r"C:\x\a.CATPart")
    assert document.ALLOWED_ROOTS_ENV == "CATIA_MCP_ALLOWED_ROOTS"


def test_missing_file_is_refused_before_catia(roots):
    conn = SimpleNamespace(ensure_connected=lambda: pytest.fail("CATIA touched"))
    tools = DocumentTools(conn, read_only=True)
    with pytest.raises(FileNotFoundError):
        tools._open_document(str(roots / "allowed" / "missing.CATPart"))


# --- 2. no-effect pocket is removed -----------------------------------------


class _Sel:
    def __init__(self):
        self.items, self.deleted = [], []

    def Clear(self):
        self.items = []

    def Add(self, o):
        self.items.append(o)

    def Delete(self):
        self.deleted.extend(self.items)
        self.items = []


def test_remove_created_feature_deletes_only_that_feature():
    sel = _Sel()
    conn = SimpleNamespace(hso=sel, refresh_display=lambda: None)
    tools = PartDesignTools(conn)
    pocket = SimpleNamespace(Name="Pocket.1")
    part = SimpleNamespace(Update=lambda: None)
    msg = tools._remove_created_feature(part, pocket)
    assert sel.deleted == [pocket]
    assert "'Pocket.1' was removed" in msg


def test_remove_created_feature_reports_failure():
    class Bad(_Sel):
        def Delete(self):
            raise RuntimeError("locked")

    conn = SimpleNamespace(hso=Bad(), refresh_display=lambda: None)
    msg = PartDesignTools(conn)._remove_created_feature(
        SimpleNamespace(Update=lambda: None), SimpleNamespace(Name="Pocket.2")
    )
    assert "could not be removed" in msg and "catia_delete_feature" in msg


# --- 3. element info ----------------------------------------------------------


def _info_tools(monkeypatch, measurable, arrays):
    conn = SimpleNamespace(ensure_connected=lambda: None, get_active_part=lambda: None)
    tools = MeasurementTools(conn)
    monkeypatch.setattr(tools, "_resolve_reference", lambda part, name: name)
    monkeypatch.setattr(
        tools, "_spa_workbench", lambda: SimpleNamespace(GetMeasurable=lambda r: measurable)
    )
    monkeypatch.setattr(measurement, "_bound_measurable", lambda m: m)

    def arr(meas, method, count):
        if method not in arrays:
            raise RuntimeError(f"{method} n/a")
        return arrays[method]

    monkeypatch.setattr(tools, "_read_measurable_array", arr)
    return tools


def test_element_info_planar_face(monkeypatch):
    tools = _info_tools(
        monkeypatch,
        SimpleNamespace(Area=1.5e-3),  # m2: 50 x 30 mm
        {"GetCOG": [25, 15, 10], "GetPlane": [0, 0, 10, 1, 0, 0, 0, 1, 0]},
    )
    out = json.loads(tools._get_element_info("Face.3"))
    assert out["area_mm2"] == pytest.approx(1500)
    assert out["surface"] == "planar"
    assert out["plane_normal"] == [0.0, 0.0, 1.0]


def test_element_info_circle_edge(monkeypatch):
    tools = _info_tools(
        monkeypatch,
        SimpleNamespace(Length=25.132741),  # mm on V5R20
        {
            "GetPointsOnCurve": [6, 10, 0, 10, 14, 0, 6, 10, 0],
            "GetCenter": [10, 10, 0],
            "GetDirection": [0, 0, 1],
        },
    )
    out = json.loads(tools._get_element_info("Edge.7"))
    assert out["curve"] == "circle" and out["full_circle"] is True
    assert out["radius_mm"] == pytest.approx(4)
    assert out["length_mm"] == pytest.approx(25.1327, abs=1e-3)


def test_element_info_line_length_in_metres_is_rescaled(monkeypatch):
    tools = _info_tools(
        monkeypatch,
        SimpleNamespace(Length=0.05),  # metres, as an MKS installation might report
        {"GetPointsOnCurve": [0, 0, 0, 25, 0, 0, 50, 0, 0]},
    )
    out = json.loads(tools._get_element_info("Edge.1"))
    assert out["curve"] == "line"
    assert out["length_mm"] == pytest.approx(50)
    assert out["direction"] == [1.0, 0.0, 0.0]


def test_element_info_rejects_tree_names(monkeypatch):
    tools = _info_tools(monkeypatch, SimpleNamespace(), {})
    with pytest.raises(ValueError):
        tools._get_element_info("Pad.1")


def test_element_info_is_read_only_tool():
    assert "catia_get_element_info" in READ_ONLY_TOOLS
