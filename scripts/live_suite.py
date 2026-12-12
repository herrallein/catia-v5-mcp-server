"""Live regression suite against a running CATIA V5 (Windows only).

Starts the server over stdio in write mode, builds NEW unsaved test documents
and checks the results against hand-computed values. It never opens, saves or
closes the user's documents: it only closes the documents it created itself,
without saving, and checks at the end that the open-document list is exactly
what it was at the start.

    python scripts/live_suite.py --out C:/temp/live
        [--only box,export,...]

Writes <out>/live_report.json and exports into <out>. Exit code 1 on failure.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from catia_mcp.ui_check import describe, leftover_windows  # noqa: E402

TOLERANCE = 1e-3  # relative


class SuiteFailure(AssertionError):
    pass


def payload(result: Any) -> Any:
    """The text answer (JSON parsed), as an agent reads it; else structuredContent.

    Read-only tools also send an envelope as structuredContent (checked
    against their outputSchema by the MCP client); their text is unchanged.
    """
    text = "\n".join(getattr(item, "text", "") for item in result.content)
    if not text and result.structuredContent is not None:
        return result.structuredContent
    try:
        return json.loads(text)
    except ValueError:
        return text


def close(actual: float, expected: float, what: str) -> None:
    if not math.isclose(actual, expected, rel_tol=TOLERANCE, abs_tol=1e-6):
        raise SuiteFailure(f"{what}: expected {expected:.6g}, got {actual:.6g}")


class Suite:
    def __init__(
        self, session: ClientSession, out: Path, read_only_params: Any, script_params: Any = None
    ) -> None:
        self.s = session
        self.out = out
        self.read_only_params = read_only_params
        self.script_params = script_params
        self.log: list[dict[str, Any]] = []
        self.created: list[str] = []

    async def call(
        self, tool: str, args: dict[str, Any] | None = None, ok: bool | None = True
    ) -> Any:
        """Call a tool; ok=True/False asserts the outcome, ok=None accepts both."""
        start = time.monotonic()
        result = await asyncio.wait_for(self.s.call_tool(tool, args or {}), timeout=180)
        data = payload(result)
        self.log.append(
            {
                "tool": tool,
                "args": args or {},
                "isError": result.isError,
                "seconds": round(time.monotonic() - start, 2),
                "result": data if isinstance(data, (dict, list)) else str(data)[:2000],
            }
        )
        if ok is True and result.isError:
            raise SuiteFailure(f"{tool}{args or ''} failed: {data}")
        if ok is False and not result.isError:
            raise SuiteFailure(f"{tool}{args or ''} should have failed: {data}")
        return data

    async def documents(self) -> list[str]:
        data = await self.call("catia_list_documents")
        # CATIA's own feature catalogs (.CATfct) load with the first part or
        # drawing of a fresh session; they are not documents.
        return [
            doc["name"] for doc in data if not str(doc["name"]).lower().endswith(".catfct")
        ] if isinstance(data, list) else []

    async def new_part(self, name: str | None = None) -> str:
        return await self.new_document("catia_new_part", name)

    async def new_document(self, tool: str, name: str | None = None) -> str:
        before = set(await self.documents())
        await self.call(tool, {"name": name} if name else {})
        added = sorted(set(await self.documents()) - before)
        if len(added) != 1:
            raise SuiteFailure(f"new document not identified: {added}")
        self.created.append(added[0])
        if name and not added[0].startswith(name + "."):
            raise SuiteFailure(f"document named {added[0]!r}, asked for {name!r}")
        return added[0]

    async def features(self) -> list[dict[str, Any]]:
        data = await self.call("catia_list_features")
        return data if isinstance(data, list) else []

    async def close_created(self) -> None:
        while self.created:
            name = self.created[-1]
            info = await self.call("catia_get_active_document_info")
            active = info.get("name") if isinstance(info, dict) else None
            if active != name:
                raise SuiteFailure(
                    f"active document is {active!r}, not the test document {name!r}; "
                    "not closing anything"
                )
            if name.lower().endswith(".catpart"):
                # leave a sketch still in edition first (fails harmlessly otherwise)
                await self.call("catia_close_sketch", ok=None)
            await self.call("catia_close_document", {"save": False})
            self.created.pop()

    async def close_sketch(self) -> str:
        """Close the open sketch and return its name (from the tool's message)."""
        text = str(await self.call("catia_close_sketch"))
        match = re.search(r"Sketch '([^']+)' closed", text)
        if not match:
            raise SuiteFailure(f"sketch name missing in {text!r}")
        return match.group(1)

    async def volume(self) -> float:
        return float((await self.call("catia_get_inertia"))["volume_mm3"])

    async def count(self, tool: str) -> int:
        data = await self.call(tool)
        return int(data["total"]) if isinstance(data, dict) else 0

    async def edges_along_z(self) -> list[str]:
        data = await self.call("catia_list_edges", {"direction": "z"})
        return [edge["name"] for edge in data["edges"]]

    # ── scenarios ──────────────────────────────────────────────

    async def scenario_box(self) -> None:
        """50x30x10 box, one R2 vertical fillet, Ø8 through pocket, Pad length 20."""
        await self.new_part()
        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 50, "y2": 30})
        sketch = await self.close_sketch()
        await self.call("catia_pad", {"height": 10, "sketch_name": sketch})
        close(await self.volume(), 15000.0, "box volume")
        box = await self.call("catia_get_bounding_box")
        close(box["dimensions"]["length_x"], 50, "box x")
        close(box["dimensions"]["length_y"], 30, "box y")
        close(box["dimensions"]["length_z"], 10, "box z")
        if (await self.count("catia_list_faces"), await self.count("catia_list_edges")) != (6, 12):
            raise SuiteFailure("box should have 6 faces and 12 edges")

        vertical = await self.edges_along_z()
        if len(vertical) != 4:
            raise SuiteFailure(f"expected 4 vertical edges, got {vertical}")
        await self.call("catia_fillet", {"radius": 2, "edge_name": vertical[0]})
        fillet_loss = (4 - math.pi) * 10
        close(await self.volume(), 15000 - fillet_loss, "volume after fillet")
        if await self.count("catia_list_faces") != 7:
            raise SuiteFailure("fillet should add one face")

        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_circle", {"cx": 25, "cy": 15, "radius": 4})
        sketch = await self.close_sketch()
        hole = math.pi * 16 * 10
        # Without 'direction' the pocket flips to the side that has material.
        await self.call("catia_pocket", {"depth": 10, "sketch_name": sketch})
        close(await self.volume(), 15000 - fillet_loss - hole, "volume after Ø8 pocket")
        if await self.count("catia_list_faces") != 8:
            raise SuiteFailure("pocket should add one cylindrical face")

        # A pinned direction that cuts nothing: the pocket removes itself and
        # must say truthfully whether CATIA took the sketch with it.
        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_circle", {"cx": 10, "cy": 10, "radius": 3})
        sketch = await self.close_sketch()
        features = len((await self.call("catia_list_features")))
        empty = await self.call(
            "catia_pocket", {"depth": 5, "sketch_name": sketch, "direction": "reverse"}, ok=None
        )
        if "FEATURE_NO_EFFECT" in str(empty):
            if len(await self.call("catia_list_features")) != features:
                raise SuiteFailure("the empty pocket stayed in the tree")
            if f"'{sketch}'" not in str(empty):
                raise SuiteFailure(f"cleanup message does not name the sketch: {empty}")
        hole += 0 if "FEATURE_NO_EFFECT" in str(empty) else math.pi * 9 * 5
        close(await self.volume(), 15000 - fillet_loss - hole, "volume after 2nd pocket")

        faces = (await self.call("catia_list_faces", {"surface": "curved"}))["faces"]
        areas = [face.get("area_mm2", 0) for face in faces]
        if not any(math.isclose(area, 2 * math.pi * 4 * 10, rel_tol=1e-4) for area in areas):
            raise SuiteFailure(f"no Ø8 hole wall of 251.327 mm2 among {areas}")

        params = await self.call("catia_get_parameters", {"filter": "Pad.1"})
        length = next(
            (p["name"] for p in params if "FirstLimit" in p["name"] and "Length" in p["name"]),
            None,
        ) if isinstance(params, list) else None
        if length is None:
            raise SuiteFailure(f"Pad.1 length parameter not found in {params}")
        await self.call("catia_set_parameter", {"name": length, "value": 20})
        close(await self.volume(), 30000 - 2 * fillet_loss - hole, "volume after Pad=20")

        inertia = await self.call("catia_get_inertia", {"density": 7850})
        close(inertia["mass_kg"], (30000 - 2 * fillet_loss - hole) * 1e-9 * 7850, "steel mass")

    async def scenario_agent_interface(self) -> None:
        """Schema, status, read-only server and error codes seen by an agent."""
        tools = (await self.s.list_tools()).tools
        if len(tools) < 118 or any(t.annotations is None for t in tools):
            raise SuiteFailure("every tool must carry annotations")
        bad = await self.call("catia_pad", {"height": 5, "sketch": "x"}, ok=False)
        if bad.get("code") != "INVALID_ARGUMENT":
            raise SuiteFailure(f"unknown argument not rejected: {bad}")
        status = await self.call("catia_status")
        if status["data"]["worker_busy"]:
            raise SuiteFailure("worker should be idle between calls")

        async with stdio_client(self.read_only_params) as (read, write):
            async with ClientSession(read, write) as ro:
                await ro.initialize()
                listed = {t.name for t in (await ro.list_tools()).tools}
                if "catia_pad" in listed or "catia_status" not in listed:
                    raise SuiteFailure("read-only listing is wrong")
                refused = payload(await ro.call_tool("catia_pad", {"height": 5}))
                if refused.get("code") != "READ_ONLY_MODE":
                    raise SuiteFailure(f"read-only server ran catia_pad: {refused}")
                launch = await ro.call_tool("catia_connect", {"launch": True})
                if "Launched" in str(payload(launch)):
                    raise SuiteFailure("read-only server must not start CATIA")

    async def scenario_export(self) -> None:
        """STEP export refuses to overwrite; PNG screenshot is a real PNG."""
        await self.new_part()
        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 10})
        await self.call("catia_close_sketch")
        await self.call("catia_pad", {"height": 5})
        step = self.out / "cylinder.stp"
        png = self.out / "cylinder.png"
        for path in (step, png):
            if path.exists():
                path.unlink()
        await self.call("catia_export", {"file_path": str(step)})
        exists = await self.call("catia_export", {"file_path": str(step)}, ok=False)
        if exists.get("code") != "FILE_EXISTS":
            raise SuiteFailure(f"overwrite not refused: {exists}")
        await self.call("catia_export", {"file_path": str(step), "overwrite": True})
        if not step.read_bytes().startswith(b"ISO-10303-21"):
            raise SuiteFailure("STEP file header missing")
        await self.call("catia_screenshot", {"file_path": str(png)})
        if not png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
            raise SuiteFailure("screenshot is not a PNG")


    async def scenario_features(self) -> None:
        """Naming, symmetric pad, feature types, circular pattern with a geoset,
        and a fillet CATIA cannot compute (removed, UPDATE_FAILED)."""
        await self.new_part("MCP_Feat")
        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 10, "y2": 10})
        await self.close_sketch()
        await self.call("catia_pad", {"height": 5, "symmetric": True})
        close(await self.volume(), 1000.0, "symmetric pad: 5 mm on each side")

        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_rectangle", {"x1": 30, "y1": -2, "x2": 34, "y2": 2})
        await self.close_sketch()
        await self.call("catia_pad", {"height": 5})
        close(await self.volume(), 1080.0, "boss volume")
        types = {f["name"]: f["type"] for f in await self.features()}
        if types.get("Pad.2") != "Pad":
            raise SuiteFailure(f"feature types not read: {types}")

        # A geometrical set no longer blocks a pattern around an origin axis.
        await self.call("catia_gsd_point", {"x": 0, "y": 0, "z": 100})
        await self.call("catia_circ_pattern", {"count": 4, "feature_name": "Pad.2"})
        close(await self.volume(), 1000.0 + 4 * 80.0, "4 bosses after the pattern")
        types = {f["name"]: f["type"] for f in await self.features()}
        if "CircPattern" not in types.values():
            raise SuiteFailure(f"pattern not in the tree: {types}")

        before = len(await self.features())
        failed = await self.call("catia_fillet", {"radius": 50, "edge_name": "Edge.1"}, ok=False)
        if failed.get("code") != "UPDATE_FAILED":
            raise SuiteFailure(f"impossible fillet not reported as UPDATE_FAILED: {failed}")
        if len(await self.features()) != before:
            raise SuiteFailure("the failed fillet stayed in the tree")
        close(await self.volume(), 1320.0, "volume unchanged after the failed fillet")
        await self.call("catia_set_view", {"view": "isometric"})

    async def scenario_assembly(self) -> None:
        """New product and part components, relative moves read back."""
        await self.new_document("catia_new_product", "MCP_Asm")
        await self.call("catia_add_new_part", {"name": "MCP_A"})
        if "MCP_A.CATPart" not in await self.documents():
            raise SuiteFailure("add_new_part did not create a CATPart document")
        comps = await self.call("catia_list_components")
        if [c["name"] for c in comps] != ["MCP_A.1"]:
            raise SuiteFailure(f"unexpected components {comps}")
        await self.call("catia_move_component", {"component_name": "MCP_A.1", "tx": 10, "ty": 20, "tz": 30})
        await self.call("catia_move_component", {"component_name": "MCP_A.1", "rz": 90})
        position = (await self.call("catia_list_components"))[0]["position"]
        for axis, value in zip("xyz", (-20, 10, 30)):
            close(position["origin"][axis], value, f"origin {axis} after the moves")
        for got, want in zip(position["x_axis"], (0, 1, 0)):
            close(got, want, "x axis after +90 deg about Z")
        missing = await self.call(
            "catia_add_component", {"file_path": str(self.out / "nope.CATPart")}, ok=False
        )
        if missing.get("code") != "FILE_NOT_FOUND":
            raise SuiteFailure(f"missing file not reported: {missing}")

    async def scenario_kinematics(self) -> None:
        """Revolute joint between two new parts, idempotent per pair, driven."""
        await self.new_document("catia_new_product", "MCP_Kin")
        for name in ("MCP_KA", "MCP_KB"):
            await self.call("catia_add_new_part", {"name": name})
        # Fixture: a Z line in geoset KinGeo of each part. The tools cannot
        # edit a component part yet (no document activation), so this goes
        # straight through COM on the two new, unsaved parts.
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        app = win32com.client.GetActiveObject("CATIA.Application")
        for name in ("MCP_KA", "MCP_KB"):
            part = app.Documents.Item(f"{name}.CATPart").Part
            geoset = part.HybridBodies.Add()
            geoset.Name = "KinGeo"
            factory = part.HybridShapeFactory
            a = factory.AddNewPointCoord(0, 0, 0)
            b = factory.AddNewPointCoord(0, 0, 50)
            geoset.AppendHybridShape(a)
            geoset.AppendHybridShape(b)
            line = factory.AddNewLinePtPt(
                part.CreateReferenceFromObject(a), part.CreateReferenceFromObject(b)
            )
            geoset.AppendHybridShape(line)
            part.Update()
        app.Documents.Item("MCP_Kin.CATProduct").Activate()
        # A component part has no window of its own: refused, nothing changes.
        refused = await self.call(
            "catia_activate_document", {"name": "MCP_KA.CATPart"}, ok=False
        )
        if refused.get("code") != "UNSUPPORTED_CAPABILITY":
            raise SuiteFailure(f"component activation not refused clearly: {refused}")
        tree = await self.call("catia_get_tree")
        names = [c["name"] for c in tree.get("components", [])]
        if names != ["MCP_KA.1", "MCP_KB.1"]:
            raise SuiteFailure(f"product tree wrong: {tree}")

        args = {
            "component_a": "MCP_KA.1", "component_b": "MCP_KB.1",
            "line_element": "KinGeo/Line.1", "command_angle_deg": 30,
        }
        first = await self.call("catia_kin_create_revolute_joint", args)
        if first.get("already_existed") or first["command"]["current_value_deg"] != 30:
            raise SuiteFailure(f"joint not made or not driven: {first}")
        again = await self.call(
            "catia_kin_create_revolute_joint",
            {"component_a": "MCP_KB.1", "component_b": "MCP_KA.1", "line_element": "KinGeo/Line.1"},
        )
        if not again.get("already_existed"):
            raise SuiteFailure(f"same pair made a second joint: {again}")
        driven = await self.call("catia_kin_drive_mechanism", {"angle_deg": 45})
        close(float(driven["current_value_deg"]), 45, "driven angle")
        refused = await self.call("catia_kin_get_mechanism_info")
        if not refused:
            raise SuiteFailure("mechanism info empty")


    async def scenario_inspection(self) -> None:
        """Tree, health check, closed-sketch read, angle, filters, view capture."""
        await self.new_part("MCP_Insp")
        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 40, "y2": 20})
        await self.call("catia_sketch_circle", {"cx": 20, "cy": 10, "radius": 5})
        sketch = await self.close_sketch()
        await self.call("catia_pad", {"height": 10, "sketch_name": sketch})

        tree = await self.call("catia_get_tree", {"detailed": True})
        body = tree["bodies"][0]
        if not body["active"] or [f["type"] for f in body["features"]] != ["Pad"]:
            raise SuiteFailure(f"tree wrong: {tree}")
        if body["features"][0].get("sketch") != sketch or not body["features"][0]["up_to_date"]:
            raise SuiteFailure(f"tree detail wrong: {tree}")

        health = await self.call("catia_check_part")
        if not health["healthy"]:
            raise SuiteFailure(f"fresh part reported unhealthy: {health}")
        close(health["bodies"][0]["volume_mm3"], 8000 - math.pi * 250, "check_part volume")

        geo = await self.call("catia_sketch_get_geometry", {"sketch_name": sketch})
        circles = [e for e in geo["elements"] if e["type"] == "circle"]
        lines = [e for e in geo["elements"] if e["type"] == "line"]
        if len(circles) != 1 or len(lines) != 4:
            raise SuiteFailure(f"closed sketch not read: {geo}")
        close(circles[0]["radius_mm"], 5, "circle radius from the closed sketch")
        close(circles[0]["center_mm"][0], 20, "circle centre x")

        tops = await self.call("catia_list_faces", {"normal": "z"})
        if tops["matching_filter"] != 2:
            raise SuiteFailure(f"expected top and bottom faces: {tops}")
        close(tops["faces"][0]["area_mm2"], 800 - math.pi * 25, "top face area")
        vertical = (await self.call("catia_list_edges", {"direction": "z"}))["edges"]
        if len(vertical) != 4:
            raise SuiteFailure(f"expected 4 vertical edges: {vertical}")
        sides = (await self.call("catia_list_faces", {"normal": "x"}))["faces"]
        angle = await self.call(
            "catia_measure_angle", {"element1": tops["faces"][0]["name"], "element2": sides[0]["name"]}
        )
        close(angle["angle_deg"], 90, "top/side angle")

        raw = await self.s.call_tool("catia_capture_view", {"view": "top", "max_px": 400})
        images = [item for item in raw.content if getattr(item, "type", "") == "image"]
        if raw.isError or len(images) != 1:
            raise SuiteFailure(f"no image returned: {raw.content}")
        import base64

        png = base64.b64decode(images[0].data)
        width, height = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
        if not png.startswith(b"\x89PNG") or max(width, height) > 400:
            raise SuiteFailure(f"capture is not a PNG within 400 px: {width}x{height}")
        (self.out / "capture_top.png").write_bytes(png)

        params = await self.call("catia_get_parameters", {"filter": "Pad.1", "limit": 50})
        lengths = [p for p in params if isinstance(p, dict) and p.get("type") == "length_mm"]
        if not lengths:
            raise SuiteFailure(f"parameter types not read: {params}")

        # Two standalone documents: switch back and forth by name.
        await self.new_part("MCP_Insp2")
        await self.call("catia_activate_document", {"name": "MCP_Insp.CATPart"})
        if (await self.call("catia_get_tree"))["document"] != "MCP_Insp.CATPart":
            raise SuiteFailure("activate_document did not switch back")
        # Cleanup closes the newest test document first, from the front.
        await self.call("catia_activate_document", {"name": "MCP_Insp2.CATPart"})


    async def scenario_workflow(self) -> None:
        """Faz 3: result block, tied rectangle, face and GSD-plane sketches,
        rib, slot, session undo, no pending update after a feature."""
        await self.new_part("MCP_Flow")
        await self.call("catia_create_sketch", {"plane": "xy"})
        rect = str(await self.call("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 40, "y2": 20}))
        if "geometry_index 4" not in rect or "Corners tied" not in rect:
            raise SuiteFailure(f"rectangle indices or corner constraints missing: {rect}")
        sketch = await self.close_sketch()
        geo = await self.call("catia_sketch_get_geometry", {"sketch_name": sketch})
        kinds = [c["type"] for c in geo["constraints"]]
        if kinds.count("coincidence") != 4 or any(c.get("status") != "ok" for c in geo["constraints"]):
            raise SuiteFailure(f"rectangle constraints wrong: {geo['constraints']}")
        pad = await self.call("catia_pad", {"height": 10, "sketch_name": sketch})
        data = pad.get("data", {}) if isinstance(pad, dict) else {}
        if data.get("created") != "Pad.1" or data.get("type") != "Pad":
            raise SuiteFailure(f"result block missing: {pad}")
        close(data["volume_mm3"]["after"], 8000, "pad volume in the result block")
        if (await self.call("catia_get_tree"))["up_to_date"] is not True:
            raise SuiteFailure("part still flagged for update after a successful pad")

        faces = (await self.call("catia_list_faces", {"normal": "z"}))["faces"]
        top = next(f["name"] for f in faces if abs(f["center_mm"]["z"] - 10) < 1e-6)
        await self.call("catia_create_sketch", {"plane": top})
        await self.call("catia_sketch_circle", {"cx": 20, "cy": 10, "radius": 3})
        boss_sketch = await self.close_sketch()
        await self.call("catia_pad", {"height": 5, "sketch_name": boss_sketch})
        close(await self.volume(), 8000 + math.pi * 9 * 5, "boss on the top face")
        undone = str(await self.call("catia_undo_last"))
        if not undone.startswith("Removed feature 'Pad.2'") or "Sketch.2" not in undone:
            raise SuiteFailure(f"undo did not remove the boss: {undone}")
        close(await self.volume(), 8000, "volume after undo")

        await self.call("catia_create_sketch", {"plane": "yz"})
        await self.call("catia_sketch_circle", {"cx": 30, "cy": 0, "radius": 2})
        profile = await self.close_sketch()
        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_line", {"x1": 0, "y1": 30, "x2": -30, "y2": 30})
        path = await self.close_sketch()
        await self.call("catia_rib", {"profile_sketch": profile, "center_curve_sketch": path})
        close(await self.volume(), 8000 + math.pi * 4 * 30, "rib volume")

        await self.call("catia_gsd_plane_offset", {"base_plane": "xy", "offset": 5, "name": "MCP_Z5"})
        await self.call("catia_create_sketch", {"plane": "yz"})
        await self.call("catia_sketch_circle", {"cx": 10, "cy": 5, "radius": 1})
        profile = await self.close_sketch()
        await self.call("catia_create_sketch", {"plane": "MCP_Z5"})
        await self.call("catia_sketch_line", {"x1": 0, "y1": 10, "x2": 30, "y2": 10})
        path = await self.close_sketch()
        await self.call("catia_slot", {"profile_sketch": profile, "center_curve_sketch": path})
        close(await self.volume(), 8000 + math.pi * 4 * 30 - math.pi * 30, "slot volume")
        health = await self.call("catia_check_part")
        if not health["healthy"] or health["part_up_to_date"] is not True:
            raise SuiteFailure(f"part not healthy after the workflow: {health}")


    async def scenario_surface(self) -> None:
        """Resources, prompts, structured output, the opt-in script tool, drawing PDF."""
        resources = {str(r.uri) for r in (await self.s.list_resources()).resources}
        if resources != {"catia://guide/workflows", "catia://guide/v5r20-limits",
                         "catia://active/tree"}:
            raise SuiteFailure(f"resources: {resources}")
        guide = (await self.s.read_resource("catia://guide/workflows")).contents[0].text
        if "catia_create_sketch" not in guide:
            raise SuiteFailure("workflow guide is empty")
        prompts = {p.name for p in (await self.s.list_prompts()).prompts}
        if prompts != {"catia_model_part", "catia_inspect_part", "catia_make_drawing"}:
            raise SuiteFailure(f"prompts: {prompts}")
        prompt = await self.s.get_prompt("catia_model_part", {"description": "a 20 mm cube"})
        if "a 20 mm cube" not in prompt.messages[0].content.text:
            raise SuiteFailure("prompt argument not filled in")

        part = await self.new_part()
        await self.call("catia_create_sketch", {"plane": "xy"})
        await self.call("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 20, "y2": 10})
        await self.close_sketch()
        await self.call("catia_pad", {"height": 5})
        tree = json.loads((await self.s.read_resource("catia://active/tree")).contents[0].text)
        if part.split(".")[0] not in json.dumps(tree):
            raise SuiteFailure(f"tree resource: {str(tree)[:300]}")
        # the MCP client validates structuredContent against outputSchema
        listed = await self.s.call_tool("catia_list_documents", {})
        items = listed.structuredContent["data"]["items"]
        names = [d["name"] for d in items if not d["name"].lower().endswith(".catfct")]
        if names != await self.documents():
            raise SuiteFailure("structured list differs from the text answer")

        async with stdio_client(self.script_params) as (read, write):
            async with ClientSession(read, write) as scripted:
                await scripted.initialize()
                code = "Function Main(n)\n Main = CATIA.Documents.Count + n\nEnd Function"
                answer = payload(await scripted.call_tool(
                    "catia_run_vbscript", {"code": code, "args": [100]}
                ))
                if answer.get("result") != 100 + len(items):
                    raise SuiteFailure(f"script result: {answer}")
        if "catia_run_vbscript" in {t.name for t in (await self.s.list_tools()).tools}:
            raise SuiteFailure("script tool listed without the flag")

        pdf = self.out / "drawing.pdf"
        if pdf.exists():
            pdf.unlink()
        # an open, unsaved part goes into an assembly and keeps its window
        await self.new_document("catia_new_product")
        await self.call("catia_add_component", {"document_name": part})
        comps = await self.call("catia_list_components")
        if [c["part_number"] for c in comps] != [part.split(".")[0]]:
            raise SuiteFailure(f"open part not added as a component: {comps}")

        await self.new_document("catia_new_drawing")
        await self.call("catia_drawing_add_view", {"part_name": part, "plane": "xy"})
        await self.call(
            "catia_drawing_add_view", {"part_name": part, "plane": "isometric", "name": "Iso"}
        )
        views = (await self.call("catia_get_tree"))["sheets"][0]["views"]
        if "Iso" not in views:
            raise SuiteFailure(f"isometric view missing: {views}")
        details = (await self.call("catia_get_tree", {"detailed": True}))["sheets"][0][
            "view_details"]
        kinds = {d["name"]: (d["kind"], d["axis"]) for d in details}
        if kinds.get("Iso") != ("isometric", None) or ("front", "+z") not in kinds.values():
            raise SuiteFailure(f"view details wrong: {details}")
        await self.call("catia_drawing_list_view_geometry", {"view_name": "Iso"}, ok=False)
        fitted = await self.s.call_tool("catia_capture_view", {"fit": True})
        if fitted.isError or "sheet fitted" not in payload(fitted):
            raise SuiteFailure(f"drawing sheet not fitted: {payload(fitted)}")
        exported = await self.call("catia_export", {"file_path": str(pdf)}, ok=None)
        if isinstance(exported, dict) and exported.get("ok") is False:
            # V5R20: no PDF through automation; the tool must say so plainly.
            if exported.get("code") != "UNSUPPORTED_CAPABILITY" or pdf.exists():
                raise SuiteFailure(f"PDF refusal is unclear: {exported}")
        elif not pdf.read_bytes().startswith(b"%PDF"):
            raise SuiteFailure("drawing export is not a PDF")

    async def scenario_protection(self) -> None:
        """--protect-open-documents: only the server's own documents are changed."""
        older = await self.new_part()  # open before the protected server starts
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "catia_mcp", "--protect-open-documents"],
            env=self.read_only_params.env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as guarded:
                await guarded.initialize()
                refused = payload(await guarded.call_tool("catia_create_sketch", {"plane": "xy"}))
                if refused.get("code") != "PROTECTED_DOCUMENT":
                    raise SuiteFailure(f"protected document was not refused: {refused}")
                made = await guarded.call_tool("catia_new_part", {})
                if made.isError:
                    raise SuiteFailure(f"new part refused: {payload(made)}")
                newer = (await self.call("catia_get_active_document_info"))["name"]
                self.created.append(newer)
                sketch = await guarded.call_tool("catia_create_sketch", {"plane": "xy"})
                if sketch.isError:
                    raise SuiteFailure(f"a new document was refused: {payload(sketch)}")
                await guarded.call_tool("catia_close_sketch", {})
                status = payload(await guarded.call_tool("catia_status", {}))
                if status["data"]["own_documents"] != [newer]:
                    raise SuiteFailure(f"own documents wrong: {status}")
                foreign = payload(await guarded.call_tool(
                    "catia_add_component", {"document_name": older}))
                if foreign.get("code") != "PROTECTED_DOCUMENT":
                    raise SuiteFailure(f"foreign component not refused: {foreign}")
        if newer == older:
            raise SuiteFailure("catia_new_part did not make a new document")


SCENARIOS = [
    "agent_interface", "box", "export", "features", "assembly", "kinematics", "inspection",
    "workflow", "surface", "protection",
]


async def run(out: Path, only: list[str]) -> dict[str, Any]:
    env = dict(os.environ, PYTHONPATH=str(REPO))
    env.setdefault("CATIA_MCP_LOG", str(out / "server.log"))
    write_params = StdioServerParameters(command=sys.executable, args=["-m", "catia_mcp"], env=env)
    ro_params = StdioServerParameters(
        command=sys.executable, args=["-m", "catia_mcp", "--read-only"], env=env
    )
    script_params = StdioServerParameters(
        command=sys.executable, args=["-m", "catia_mcp", "--enable-script-tool"], env=env
    )
    report: dict[str, Any] = {"scenarios": {}, "documents_unchanged": False, "leftover_windows": [], "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    async with stdio_client(write_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            suite = Suite(session, out, ro_params, script_params)
            status = await suite.call("catia_status")
            if status["data"]["worker_busy"]:
                raise SuiteFailure("server busy at start")
            await suite.call("catia_connect")
            windows = leftover_windows()
            if windows:
                raise SuiteFailure(f"CATIA already shows {describe(windows)}; close it first")
            documents_before = await suite.documents()
            report["documents_before"] = documents_before
            for name in only:
                start = time.monotonic()
                first_log = len(suite.log)
                try:
                    await getattr(suite, f"scenario_{name}")()
                    outcome: dict[str, Any] = {"ok": True}
                except Exception as error:  # report every scenario
                    # Unwrap anyio task-group wrappers (BaseExceptionGroup is 3.11+).
                    while len(getattr(error, "exceptions", ())) == 1:
                        error = error.exceptions[0]
                    outcome = {"ok": False, "error": f"{type(error).__name__}: {error}"}
                finally:
                    try:
                        await suite.close_created()
                    except Exception as error:
                        outcome = {"ok": False, "error": f"cleanup: {error}"}
                outcome["seconds"] = round(time.monotonic() - start, 1)
                outcome["calls"] = suite.log[first_log:]
                report["scenarios"][name] = outcome
                mark = "PASS" if outcome["ok"] else "FAIL"
                print(f"{mark} {name} ({outcome['seconds']} s)"
                      + ("" if outcome["ok"] else f": {outcome['error']}"), flush=True)
            documents_after = await suite.documents()
            report["documents_after"] = documents_after
            report["documents_unchanged"] = documents_after == documents_before
            # dialogs or topmost balloons CATIA left on screen (reported, never clicked)
            report["leftover_windows"] = leftover_windows()
    report["ok"] = report["documents_unchanged"] and not report["leftover_windows"] and all(
        item["ok"] for item in report["scenarios"].values()
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="Folder for the report and exports")
    parser.add_argument("--only", default=",".join(SCENARIOS), help="Comma-separated scenarios")
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    names = [name.strip() for name in args.only.split(",") if name.strip()]
    unknown = sorted(set(names) - set(SCENARIOS))
    if unknown:
        parser.error(f"unknown scenarios {unknown}; known: {SCENARIOS}")
    report = asyncio.run(run(out, names))
    (out / "live_report.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False, default=str), encoding="utf-8"
    )
    print("documents unchanged:", report["documents_unchanged"])
    print("CATIA windows left on screen:", describe(report["leftover_windows"]) or "none")
    print("RESULT:", "PASS" if report["ok"] else "FAIL")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
