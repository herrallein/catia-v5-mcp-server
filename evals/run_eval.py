"""Agent evaluation: Claude Code runs CATIA tasks through this MCP server.

Each task in evals/tasks.jsonl is given to `claude -p` with only the CATIA
MCP server (strict MCP config, no built-in tools). The result is checked on
the model the agent left in CATIA, and from the numbers in its answer:

    python evals/run_eval.py --out <folder> [--label new] [--server-path <repo>]
        [--only W1_box_hole,R1_largest_face] [--model sonnet] [--modes write,read]

Safety, because this drives the user's live CATIA session:
- write tasks run the agent's server with --protect-open-documents, so it
  changes only documents it created itself; a server version without that
  flag gets only the read tasks (in --read-only mode);
- the runner's own control server (this repository) does the setup, the
  checks and the cleanup: it closes, without saving, only documents that
  appeared during the task AND were never saved to disk (a file from disk is
  never closed by the runner); the run stops if the document list does not
  come back to what it was, or on any error, after cleaning up;
- nothing is saved; transcripts and the report go to --out;
- do not work in CATIA while it runs.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from catia_mcp.ui_check import describe, leftover_windows  # noqa: E402

TASKS = Path(__file__).with_name("tasks.jsonl")

RULES = {
    "write": (
        "\n\nRules for this session: the documents that are already open in CATIA belong to "
        "the user; do not change, save or close them. Work only in new documents you create. "
        "Do not save anything to disk. When you are done, leave your result document open "
        "and active, and end with a short answer that gives the requested numbers."
    ),
    "read": (
        "\n\nRules for this session: change nothing in CATIA. End with a short answer that "
        "gives the requested numbers with their units."
    ),
}


class EvalAbort(RuntimeError):
    """The CATIA document list did not come back: stop before the next task."""


def load_tasks(path: Path = TASKS) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def numbers_in(text: str) -> list[float]:
    """Numbers in an answer: '14,463.01', '14 463,01' and '1.449,7' style included."""
    text = text.replace("\u2212", "-")  # Unicode minus
    # Every plain number too, so '(90, 50)' and '90,50' also give 90 and 50.
    found = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", text)]
    # Space as thousands separator: '14 463,01' / '14 463.01'.
    for raw in re.findall(r"-?\d{1,3}(?: \d{3})+(?:[.,]\d+)?", text):
        found.append(float(raw.replace(" ", "").replace(",", ".")))
    for raw in re.findall(r"-?\d[\d,.  ]*\d|-?\d", text):
        token = re.sub(r"[  ]", "", raw)
        if "," in token and "." in token:
            token = token.replace(",", "") if token.rfind(".") > token.rfind(",") else (
                token.replace(".", "").replace(",", ".")
            )
        elif "," in token:
            head, _, tail = token.rpartition(",")
            token = token.replace(",", "") if len(tail) == 3 else head.replace(",", "") + "." + tail
        try:
            found.append(float(token))
        except ValueError:
            continue
    return found


def answer_ok(text: str, expected: list[list[float]]) -> list[str]:
    """Failures for expected [value, rel_tol] pairs not found in the answer."""
    values = numbers_in(text)
    missing = []
    for value, tolerance in expected:
        if not any(
            math.isclose(v, value, rel_tol=tolerance, abs_tol=1e-9) for v in values
        ):
            missing.append(f"answer lacks {value:g}")
    return missing


def summarize_stream(lines: list[str]) -> dict[str, Any]:
    """Tool calls, tool errors, turns, cost and the final answer from stream-json."""
    stats: dict[str, Any] = {
        "tool_calls": 0, "tool_errors": 0, "tools": [], "turns": None, "cost_usd": None,
        "answer": "", "agent_error": None,
    }
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    stats["tool_calls"] += 1
                    stats["tools"].append(str(block.get("name", "")).removeprefix("mcp__catia__"))
        elif kind == "user":
            content = event.get("message", {}).get("content", [])
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_result" and block.get("is_error"):
                    stats["tool_errors"] += 1
        elif kind == "result":
            stats["turns"] = event.get("num_turns")
            stats["cost_usd"] = event.get("total_cost_usd")
            stats["answer"] = str(event.get("result") or "")
            if event.get("is_error") or event.get("subtype") != "success":
                stats["agent_error"] = event.get("subtype") or "error"
    return stats


def payload(result: Any) -> Any:
    text = "\n".join(getattr(item, "text", "") for item in result.content)
    try:
        return json.loads(text)
    except ValueError:
        return text


class Control:
    """The runner's own MCP session: setup, checks and cleanup."""

    def __init__(self, session: ClientSession) -> None:
        self.s = session

    async def call(self, tool: str, args: dict[str, Any] | None = None) -> tuple[bool, Any]:
        result = await asyncio.wait_for(self.s.call_tool(tool, args or {}), timeout=180)
        return (not result.isError), payload(result)

    async def listing(self) -> list[dict[str, Any]]:
        ok, data = await self.call("catia_list_documents")
        if ok and isinstance(data, list):
            # CATIA loads its own feature catalogs (.CATfct) on the first part or
            # drawing of a session; they are not documents anyone works on.
            return [doc for doc in data if not str(doc.get("name", "")).lower().endswith(".catfct")]
        if ok and data == "No documents open in CATIA":
            return []
        raise EvalAbort(f"cannot read the document list: {str(data)[:200]}")

    async def documents(self) -> list[str]:
        return [doc["name"] for doc in await self.listing()]

    async def active_name(self) -> str | None:
        ok, info = await self.call("catia_get_active_document_info")
        if ok and isinstance(info, dict):
            name = info.get("name") or (info.get("data") or {}).get("name")
            return str(name) if name else None
        return None

    async def activate(self, name: str) -> bool:
        ok, _ = await self.call("catia_activate_document", {"name": name})
        return ok

    async def close_new(self, before: list[str]) -> list[str]:
        """Close, without saving, every document not in *before* that has never been
        saved (no folder in its path); return what is left over."""
        for _ in range(6):
            listing = [doc for doc in await self.listing() if doc["name"] not in before]
            extra = [
                doc["name"] for doc in listing
                if "\\" not in str(doc.get("path", "")) and "/" not in str(doc.get("path", ""))
            ]
            if not extra:
                break
            progress = False
            for name in reversed(extra):
                if name not in await self.documents():
                    continue
                if await self.activate(name):
                    if name.lower().endswith(".catpart"):
                        # leave a sketch the agent left in edition (best effort:
                        # it fails harmlessly when no sketch is open)
                        await self.call("catia_close_sketch")
                    ok, _ = await self.call("catia_close_document", {"save": False})
                    progress = progress or ok
            if not progress:
                break
        return [name for name in await self.documents() if name not in before]

    async def check_part(self, name: str, spec: dict[str, Any]) -> list[str]:
        if not await self.activate(name):
            return [f"cannot activate {name}"]
        problems = []
        ok, inertia = await self.call("catia_get_inertia")
        volume = inertia.get("volume_mm3") if ok and isinstance(inertia, dict) else None
        if "volume_mm3" in spec and (
            volume is None or not math.isclose(volume, spec["volume_mm3"], rel_tol=1e-3)
        ):
            problems.append(f"volume {volume} != {spec['volume_mm3']}")
        if "bbox" in spec:
            ok, box = await self.call("catia_get_bounding_box")
            dims = box.get("dimensions", {}) if ok and isinstance(box, dict) else {}
            got = [dims.get(k) for k in ("length_x", "length_y", "length_z")]
            if any(g is None or not math.isclose(g, w, rel_tol=1e-3, abs_tol=1e-3)
                   for g, w in zip(got, spec["bbox"])):
                problems.append(f"bbox {got} != {spec['bbox']}")
        if "pad_count" in spec:
            ok, features = await self.call("catia_list_features")
            pads = [f for f in features if str(f.get("type", "")).lower() == "pad"] if (
                ok and isinstance(features, list)) else []
            if len(pads) != spec["pad_count"]:
                problems.append(f"{len(pads)} pads, expected {spec['pad_count']}")
        if "absent_types" in spec:
            ok, features = await self.call("catia_list_features")
            types = {str(f.get("type", "")).lower() for f in features} if (
                ok and isinstance(features, list)) else set()
            for kind in spec["absent_types"]:
                if kind.lower() in types:
                    problems.append(f"a {kind} feature is still in the part")
        if "gsd_surface_mm2" in spec:
            # Any element of a geometrical set with that area (names are the
            # agent's choice, so they are not checked).
            ok, listing = await self.call("catia_gsd_list_elements")
            names = [
                str(element) for geoset in (listing or {}).get("geometrical_sets", [])
                for element in geoset.get("elements", [])
            ] if ok and isinstance(listing, dict) else []
            areas = []
            for name in names:
                ok, info = await self.call("catia_get_element_info", {"element": name})
                if ok and isinstance(info, dict) and "area_mm2" in info:
                    areas.append(info["area_mm2"])
            if not any(math.isclose(a, spec["gsd_surface_mm2"], rel_tol=2e-3) for a in areas):
                problems.append(
                    f"no surface of {spec['gsd_surface_mm2']} mm2 in the geometrical sets "
                    f"({names}, areas {areas})"
                )
        return problems

    async def check_product(self, name: str, spec: dict[str, Any]) -> list[str]:
        if not await self.activate(name):
            return [f"cannot activate {name}"]
        problems = []
        ok, comps = await self.call("catia_list_components")
        count = len(comps) if ok and isinstance(comps, list) else 0
        if count != spec["components"]:
            problems.append(f"{count} components, expected {spec['components']}")
        ok, constraints = await self.call("catia_list_constraints")
        rows = constraints if ok and isinstance(constraints, list) else []
        text = json.dumps(rows).lower()
        for kind in spec.get("constraint_types", []):
            if kind not in text:
                problems.append(f"no {kind} constraint")
        if any(row.get("status") == "broken" for row in rows if isinstance(row, dict)):
            problems.append("a constraint is broken")
        if "joints_min" in spec or "commands_min" in spec:
            ok, info = await self.call("catia_kin_get_mechanism_info")
            mechanisms = info.get("mechanisms", []) if ok and isinstance(info, dict) else []
            joints = sum(len(m.get("joints", [])) for m in mechanisms)
            commands = sum(len(m.get("commands", [])) for m in mechanisms)
            if joints < spec.get("joints_min", 0):
                problems.append(f"{joints} joints, expected >= {spec['joints_min']}")
            if commands < spec.get("commands_min", 0):
                problems.append(f"{commands} commands, expected >= {spec['commands_min']}")
            joint_types = json.dumps(mechanisms).lower()
            for kind in spec.get("joint_types", []):
                if kind not in joint_types:
                    problems.append(f"no {kind} joint")
        return problems

    async def check_drawing(self, name: str, spec: dict[str, Any]) -> list[str]:
        if not await self.activate(name):
            return [f"cannot activate {name}"]
        ok, tree = await self.call("catia_get_tree", {"detailed": True})
        sheets = tree.get("sheets", []) if ok and isinstance(tree, dict) else []
        details = [view for sheet in sheets for view in sheet.get("view_details", [])]
        problems = []
        if len(details) < spec.get("views_min", 0):
            problems.append(
                f"{len(details)} views {[v.get('name') for v in details]}, "
                f"expected >= {spec['views_min']}"
            )
        axes = {v["axis"] for v in details if v.get("axis")}
        if len(axes) < spec.get("axis_views_min", 0):
            problems.append(f"views along {sorted(axes)}, expected >= {spec['axis_views_min']} axes")
        for kind in ("isometric", "section"):
            wanted = spec.get(f"{kind}_min", 0)
            found = sum(1 for v in details if v.get("kind") == kind)
            if found < wanted:
                problems.append(f"{found} {kind} views, expected >= {wanted}")
        return problems


def agent_config(path: Path, server_path: Path, mode: str) -> None:
    args = ["-m", "catia_mcp", "--read-only" if mode == "read" else "--protect-open-documents"]
    config = {
        "mcpServers": {
            "catia": {
                "type": "stdio",
                "command": sys.executable,
                "args": args,
                "env": {"PYTHONPATH": str(server_path), "CATIA_MCP_LOG": str(path.with_suffix(".log"))},
            }
        }
    }
    path.write_text(json.dumps(config, indent=1), encoding="utf-8")


def supports_protection(server_path: Path) -> bool:
    env = dict(os.environ, PYTHONPATH=str(server_path))
    out = subprocess.run(
        [sys.executable, "-m", "catia_mcp", "--help"], capture_output=True, text=True, env=env,
        timeout=60, stdin=subprocess.DEVNULL, cwd=server_path,  # not this checkout's package
    )
    return "--protect-open-documents" in out.stdout


def run_agent(prompt: str, config: Path, cwd: Path, model: str, budget: float,
              timeout: int) -> tuple[list[str], float]:
    claude = shutil.which("claude")
    if claude is None:
        raise RuntimeError("claude CLI not found on PATH")
    command = [
        claude, "-p", prompt, "--model", model, "--strict-mcp-config",
        "--mcp-config", str(config), "--tools", "", "--allowedTools", "mcp__catia",
        "--setting-sources", "project", "--output-format", "stream-json", "--verbose",
        "--no-session-persistence", "--max-budget-usd", str(budget),
    ]
    env = dict(os.environ, BEYIN_V3_SKIP="1")
    start = time.monotonic()
    process = subprocess.Popen(
        command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
    )
    try:
        out, _ = process.communicate(timeout=timeout)
        lines = out.splitlines()
    except subprocess.TimeoutExpired:
        # Kill the whole tree: the agent's MCP server must not keep driving CATIA
        # while the runner cleans up.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                       capture_output=True, check=False)
        out, _ = process.communicate(timeout=60)
        lines = (out or "").splitlines()
        lines.append(json.dumps({"type": "result", "subtype": "timeout", "is_error": True}))
    return lines, time.monotonic() - start


async def run(args: argparse.Namespace, rows: list[dict[str, Any]]) -> None:
    tasks = load_tasks()
    if args.only:
        wanted = set(args.only.split(","))
        tasks = [task for task in tasks if task["id"] in wanted]
    modes = set(args.modes.split(","))
    server_path = Path(args.server_path).resolve()
    if "write" in modes and not supports_protection(server_path):
        print(f"{server_path} has no --protect-open-documents: write tasks skipped", flush=True)
        modes.discard("write")
    tasks = [task for task in tasks if task["mode"] in modes]
    out = Path(args.out).resolve()
    (out / "transcripts").mkdir(parents=True, exist_ok=True)
    cwd = out / "cwd"
    cwd.mkdir(exist_ok=True)

    env = dict(os.environ, PYTHONPATH=str(REPO), CATIA_MCP_LOG=str(out / "control.log"))
    params = StdioServerParameters(command=sys.executable, args=["-m", "catia_mcp"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            control = Control(session)
            await control.call("catia_connect")
            windows = leftover_windows()
            if windows:
                raise EvalAbort(
                    f"CATIA already shows {describe(windows)}; close it before the run"
                )
            start_docs = await control.documents()
            for attempt in range(1, args.repeat + 1):
                for task in tasks:
                    before = await control.documents()
                    if before != start_docs:
                        raise EvalAbort(f"document list changed: {before} vs {start_docs}")
                    try:
                        await run_task(
                            args, control, task, out, server_path, cwd, before, rows, attempt
                        )
                    finally:
                        leftovers = await control.close_new(start_docs)
                    if leftovers:
                        raise EvalAbort(f"could not close {leftovers}; stopping")
                    windows = leftover_windows()
                    if windows:
                        # A modal dialog or a topmost balloon blocks the user and
                        # the next tasks: report it, click nothing, stop.
                        found = f"CATIA window left on screen: {describe(windows)}"
                        if rows and rows[-1]["id"] == task["id"]:
                            rows[-1]["success"] = False
                            rows[-1]["problems"] = "; ".join(
                                p for p in (rows[-1]["problems"], found) if p
                            )
                        raise EvalAbort(f"{task['id']}#{attempt}: {found}")
                    spent = sum(row.get("cost_usd") or 0 for row in rows)
                    if args.max_cost and spent > args.max_cost:
                        raise EvalAbort(f"cost {spent:.2f} USD passed --max-cost {args.max_cost}")
            if await control.documents() != start_docs:
                raise EvalAbort("document list differs from the start")


async def run_task(
    args: argparse.Namespace, control: Control, task: dict[str, Any], out: Path,
    server_path: Path, cwd: Path, before: list[str], rows: list[dict[str, Any]],
    attempt: int = 1,
) -> None:
    row: dict[str, Any] = {
        "label": args.label, "model": args.model, "attempt": attempt, "id": task["id"],
        "mode": task["mode"],
    }
    problems: list[str] = []
    for tool, tool_args in task.get("setup", []):
        ok, data = await control.call(tool, tool_args)
        if not ok:
            problems.append(f"setup {tool} failed: {str(data)[:200]}")
            break
    if not problems:
        config = out / f"mcp_{args.label}_{task['mode']}.json"
        agent_config(config, server_path, task["mode"])
        lines, seconds = await asyncio.to_thread(
            run_agent, task["prompt"] + RULES[task["mode"]], config, cwd,
            args.model, args.budget, args.timeout,
        )
        (out / "transcripts" / f"{args.label}_{task['id']}_{attempt}.jsonl").write_text(
            "\n".join(lines), encoding="utf-8"
        )
        stats = summarize_stream(lines)
        row.update({k: v for k, v in stats.items() if k not in ("tools",)})
        row["tools"] = " ".join(stats["tools"])
        row["duration_s"] = round(seconds, 1)
        if stats["agent_error"]:
            problems.append(f"agent ended with {stats['agent_error']}")
        problems += answer_ok(stats["answer"], task["checks"].get("answer", []))
        new_docs = [name for name in await control.documents() if name not in before]
        active = await control.active_name()
        problems += await check_model(control, task, new_docs, active)
        row["new_documents"] = " ".join(new_docs)
    row["success"] = not problems
    row["problems"] = "; ".join(problems)
    rows.append(row)
    mark = "PASS" if row["success"] else "FAIL"
    print(f"{mark} {task['id']}#{attempt} calls={row.get('tool_calls')} "
          f"errors={row.get('tool_errors')} {row.get('duration_s')} s "
          f"${row.get('cost_usd')} {row['problems']}", flush=True)


async def check_model(
    control: Control, task: dict[str, Any], new_docs: list[str], active: str | None
) -> list[str]:
    """Check the result document: the one the agent left ACTIVE, which must be a
    new document of the expected kind (the task rules ask for that)."""
    checks = task["checks"]
    for kind, suffix in (("part", ".catpart"), ("product", ".catproduct"),
                         ("drawing", ".catdrawing")):
        if kind not in checks:
            continue
        if not any(name.lower().endswith(suffix) for name in new_docs):
            return [f"no new {kind} document"]
        if active not in new_docs or not str(active).lower().endswith(suffix):
            return [f"the result {kind} is not the active document (active: {active})"]
        return await getattr(control, f"check_{kind}")(active, checks[kind])
    return []


def write_report(rows: list[dict[str, Any]], out: Path, label: str) -> dict[str, Any]:
    fields = ["label", "model", "attempt", "id", "mode", "success", "tool_calls", "tool_errors",
              "turns", "duration_s", "cost_usd", "agent_error", "problems", "new_documents",
              "tools"]
    path = out / f"results_{label}.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    ran = [row for row in rows if "tool_calls" in row]
    summary = {
        "label": label,
        "tasks": len(rows),
        "passed": sum(1 for row in rows if row["success"]),
        "mean_tool_calls": round(sum(r["tool_calls"] for r in ran) / len(ran), 1) if ran else None,
        "tool_errors": sum(r["tool_errors"] for r in ran),
        "cost_usd": round(sum(r["cost_usd"] or 0 for r in ran), 3),
        "minutes": round(sum(r["duration_s"] for r in ran) / 60, 1),
        "per_task": {
            task: f"{sum(1 for r in rows if r['id'] == task and r['success'])}/"
            f"{sum(1 for r in rows if r['id'] == task)}"
            for task in dict.fromkeys(row["id"] for row in rows)
        },
    }
    (out / f"summary_{label}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="Folder for transcripts and results")
    parser.add_argument("--label", default="new", help="Name of this run in the report")
    parser.add_argument("--server-path", default=str(REPO),
                        help="Repository whose catia_mcp the agent uses (default: this one)")
    parser.add_argument("--only", default="", help="Comma-separated task ids")
    parser.add_argument("--modes", default="write,read", help="write, read or both")
    parser.add_argument("--model", default="sonnet", help="Model for the agent (claude --model)")
    parser.add_argument("--budget", type=float, default=3.0, help="USD limit per task")
    parser.add_argument("--timeout", type=int, default=900, help="Seconds per task")
    parser.add_argument("--repeat", type=int, default=1, help="Runs of every task")
    parser.add_argument("--max-cost", type=float, default=0.0,
                        help="Stop (after cleaning up) once the run has cost more USD")
    args = parser.parse_args()
    out = Path(args.out).resolve()
    rows: list[dict[str, Any]] = []
    code = 0
    try:
        asyncio.run(run(args, rows))
    except EvalAbort as error:
        print(f"ABORTED: {error}", flush=True)
        code = 2
    except (Exception, KeyboardInterrupt) as error:  # the partial report still counts
        print(f"ABORTED: {type(error).__name__}: {error}", flush=True)
        code = 2
    summary = write_report(rows, out, args.label)
    print(json.dumps(summary), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
