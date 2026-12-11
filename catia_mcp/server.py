"""MCP transport with one shared CATIA connection and one serial STA worker."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from jsonschema import ValidationError, validate
from mcp.server import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolResult,
    GetPromptResult,
    Prompt,
    Resource,
    TextContent,
    Tool,
)

from catia_mcp import guides
from catia_mcp.agent_meta import (
    INSTRUCTIONS,
    READ_ONLY_TOOLS,
    STATUS_DEFINITION,
    STATUS_TOOL,
    STRUCTURED_TOOLS,
    classify_error,
    finalize_definition,
)
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import operation_result
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.diagnostics import DiagnosticsTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.drawing import DraftingTools
from catia_mcp.tools.export import ExportTools
from catia_mcp.tools.gsd import GSDTools
from catia_mcp.tools.inspection import InspectionTools
from catia_mcp.tools.kinematics import KinematicsTools
from catia_mcp.tools.knowledge import KnowledgeTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.script import ScriptTools
from catia_mcp.tools.sketcher import SketcherTools

__all__ = ["CATIAMCPServer", "READ_ONLY_TOOLS", "main", "parse_args"]

DEFAULT_CALL_TIMEOUT_S = 100.0
LOG_ARGUMENT_CHARS = 300


def log_path() -> str:
    """Log file: CATIA_MCP_LOG, else %LOCALAPPDATA%\\catia-mcp\\catia_mcp.log."""
    configured = os.environ.get("CATIA_MCP_LOG", "").strip()
    if configured:
        return configured
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "catia-mcp", "catia_mcp.log")


def _log_handlers() -> list[logging.Handler]:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        path = log_path()
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        handlers.insert(
            0,
            logging.handlers.RotatingFileHandler(
                path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
            ),
        )
    except OSError:
        pass  # an unwritable log location must not stop the server
    return handlers


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    handlers=_log_handlers(),
)
logger = logging.getLogger("catia_mcp")


def call_timeout_from_env() -> float:
    raw = os.environ.get("CATIA_MCP_CALL_TIMEOUT", "").strip()
    if not raw:
        return DEFAULT_CALL_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_CALL_TIMEOUT_S
    if not math.isfinite(value):  # inf/nan would break the JSON of catia_status
        return DEFAULT_CALL_TIMEOUT_S
    return max(0.0, value)


def _preview(arguments: dict[str, Any]) -> str:
    text = json.dumps(arguments, ensure_ascii=False, default=str)
    if len(text) > LOG_ARGUMENT_CHARS:
        text = text[:LOG_ARGUMENT_CHARS] + "..."
    return text


class _Ticket:
    """One submitted call: lets a timed-out call that has not started be dropped."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.lock = threading.Lock()
        self.started = False
        self.abandoned = False

    def start(self) -> bool:
        with self.lock:
            if self.abandoned:
                return False
            self.started = True
            return True

    def abandon(self) -> bool:
        """Mark the call as dropped; False when it already started."""
        with self.lock:
            if self.started:
                return False
            self.abandoned = True
            return True


def structured_result(data: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[
            TextContent(
                type="text", text=json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
            )
        ],
        structuredContent=data,
        isError=data.get("ok") is not True,
    )


# With --protect-open-documents only documents this server created can be
# changed. These write tools create a document or only touch the view or a
# file on disk, so they run whatever document is active.
PROTECTION_EXEMPT_TOOLS = frozenset(
    {
        "catia_new_part",
        "catia_new_product",
        "catia_new_drawing",
        "catia_export",
        "catia_screenshot",
        "catia_set_view",
        "catia_fit_all",
    }
)
# Tools whose new documents become the server's own.
CREATING_TOOLS = frozenset(
    {"catia_new_part", "catia_new_product", "catia_new_drawing", "catia_add_new_part"}
)


def structured_success(tool: str, result: str | CallToolResult) -> CallToolResult:
    """A successful read-only answer with structuredContent (OUTPUT_SCHEMA).

    The text the tool wrote stays the text content; structuredContent holds
    the same answer parsed: a JSON object as data, a JSON list as data.items,
    plain text as the message.
    """
    if isinstance(result, CallToolResult):
        if result.structuredContent is not None:
            return result
        content = list(result.content)
        text = "\n".join(getattr(item, "text", "") for item in content)
    else:
        text = result
        content = [TextContent(type="text", text=text)]
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        data, message = parsed, "Answer in data."
    elif isinstance(parsed, list):
        data, message = {"items": parsed}, f"{len(parsed)} item(s) in data.items."
    else:
        data, message = {}, text
    envelope = operation_result(
        tool=tool, ok=True, code="OK", message=message, data=data, modified=False
    )
    return CallToolResult(content=content, structuredContent=envelope, isError=False)


def failure(
    code: str, message: str, stage: str, modified: bool | None, tool: str
) -> CallToolResult:
    return structured_result(
        operation_result(
            tool=tool,
            ok=False,
            code=code,
            message=message,
            data={"failure_stage": stage},
            modified=modified,
        )
    )


class CATIAMCPServer:
    def __init__(
        self,
        read_only: bool = False,
        call_timeout: float | None = None,
        enable_script: bool = False,
        protect_open_documents: bool = False,
    ) -> None:
        self.read_only = read_only
        if protect_open_documents and enable_script and not read_only:
            raise ValueError(
                "--protect-open-documents and --enable-script-tool exclude each other: a "
                "script can reach every document."
            )
        # With protection on, only documents this server created (FullName) can
        # be changed; everything else, open now or opened later, is the user's.
        self.protect_open_documents = protect_open_documents
        self._own: set[str] = set()
        self.call_timeout = call_timeout_from_env() if call_timeout is None else call_timeout
        self.server = Server("catia-v5-mcp", instructions=INSTRUCTIONS)
        self.connection = CATIAConnection()
        # Read-only clients may attach to a running CATIA but never start one.
        self.connection.allow_launch = not read_only
        self._current: tuple[str, float] | None = None
        self._inflight = 0
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="catia-sta")
        self.document_tools = DocumentTools(self.connection)
        self.sketcher_tools = SketcherTools(self.connection)
        self.part_design_tools = PartDesignTools(self.connection)
        self.gsd_tools = GSDTools(self.connection)
        self.diagnostics_tools = DiagnosticsTools(self.connection)
        self.drafting_tools = DraftingTools(self.connection)
        self.knowledge_tools = KnowledgeTools(self.connection)
        self.kinematics_tools = KinematicsTools(self.connection)
        self.assembly_tools = AssemblyTools(self.connection)
        self.measurement_tools = MeasurementTools(self.connection)
        self.export_tools = ExportTools(self.connection)
        self.inspection_tools = InspectionTools(self.connection)
        self._tool_modules = [
            self.document_tools,
            self.sketcher_tools,
            self.part_design_tools,
            self.gsd_tools,
            self.diagnostics_tools,
            self.drafting_tools,
            self.knowledge_tools,
            self.kinematics_tools,
            self.assembly_tools,
            self.measurement_tools,
            self.export_tools,
            self.inspection_tools,
        ]
        if enable_script and not read_only:
            self._tool_modules.append(ScriptTools(self.connection))
        self._tool_router: dict[str, Any] = {}
        self._schemas: dict[str, dict] = {}
        self._definitions: list[dict[str, Any]] = []
        sources = [(module, module.get_tool_definitions()) for module in self._tool_modules]
        sources.insert(0, (None, [STATUS_DEFINITION]))
        seen: set[str] = set()
        for module, definitions in sources:
            for raw_definition in definitions:
                definition = finalize_definition(raw_definition)
                name = definition["name"]
                if name in seen:
                    raise ValueError(f"Duplicate tool: {name}")
                seen.add(name)
                if read_only and name not in READ_ONLY_TOOLS:
                    continue
                self._tool_router[name] = module
                self._schemas[name] = definition["inputSchema"]
                self._definitions.append(definition)
        # Handles and own documents of an old CATIA session mean nothing now.
        self.connection.add_reset_listener(self._own.clear)
        self._setup_handlers()

    def _setup_handlers(self) -> None:
        @self.server.list_tools()
        async def handle_list_tools() -> list[Tool]:
            return [Tool(**definition) for definition in self._definitions]

        @self.server.call_tool(validate_input=False)
        async def handle_call_tool(name: str, arguments: dict[str, Any] | None) -> CallToolResult:
            return await self.call_tool(name, arguments or {})

        @self.server.list_resources()
        async def handle_list_resources() -> list[Resource]:
            return [Resource(**resource) for resource in guides.RESOURCES]

        @self.server.read_resource()
        async def handle_read_resource(uri: Any) -> list[ReadResourceContents]:
            return await self.read_resource(str(uri))

        @self.server.list_prompts()
        async def handle_list_prompts() -> list[Prompt]:
            return guides.list_prompts(self.read_only)

        @self.server.get_prompt()
        async def handle_get_prompt(
            name: str, arguments: dict[str, str] | None
        ) -> GetPromptResult:
            return guides.get_prompt(name, arguments, self.read_only)

    async def read_resource(self, uri: str) -> list[ReadResourceContents]:
        if uri in guides.STATIC_RESOURCES:
            return [ReadResourceContents(guides.STATIC_RESOURCES[uri], "text/markdown")]
        if uri == guides.TREE_URI:
            # Through the STA worker like a tool call (busy and time limits apply).
            result = await self.call_tool("catia_get_tree", {})
            if result.isError:
                envelope = result.structuredContent or {}
                raise RuntimeError(
                    f"{envelope.get('code', 'ERROR')}: {envelope.get('message', 'tree not read')}"
                )
            text = "\n".join(getattr(item, "text", "") for item in result.content)
            return [ReadResourceContents(text, "application/json")]
        raise ValueError(f"Unknown resource: {uri}")

    def status(self) -> dict[str, Any]:
        """Server state read without the STA worker (never touches COM)."""
        current = self._current
        busy = current is not None
        return {
            "read_only": self.read_only,
            "worker_busy": busy,
            "current_tool": current[0] if busy else None,
            "running_for_s": round(time.monotonic() - current[1], 1) if busy else 0.0,
            "queued_calls": max(0, self._inflight - (1 if busy else 0)),
            "connection_cached": self.connection.app is not None,
            "call_timeout_s": self.call_timeout,
            "tool_count": len(self._tool_router),
            "protection": self.protect_open_documents,
            "own_documents": sorted(self._own),
        }

    def _status_result(self) -> CallToolResult:
        data = self.status()
        if data["worker_busy"]:
            message = (
                f"Busy: {data['current_tool']} has been running for {data['running_for_s']} s"
                f" ({data['queued_calls']} call(s) waiting)."
            )
        else:
            message = "Idle: no CATIA call is running."
        return structured_result(
            operation_result(
                tool=STATUS_TOOL, ok=True, code="OK", message=message, data=data, modified=False
            )
        )

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name == STATUS_TOOL and name in self._tool_router:
            return self._status_result()
        ticket = _Ticket(name)
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(self._executor, self._run_ticket, ticket, arguments)
        self._inflight += 1

        def finished(completed: Any) -> None:
            self._inflight -= 1
            if not completed.cancelled():
                completed.exception()  # consume, so an abandoned failure is not reported

        future.add_done_callback(finished)
        try:
            if self.call_timeout > 0:
                return await asyncio.wait_for(asyncio.shield(future), self.call_timeout)
            return await asyncio.shield(future)
        except asyncio.TimeoutError:
            return self._timeout_result(ticket)
        except asyncio.CancelledError:
            ticket.abandon()
            raise

    def _timeout_result(self, ticket: _Ticket) -> CallToolResult:
        status = self.status()
        if ticket.abandon():
            message = (
                f"{ticket.name} was NOT run: CATIA did not finish the previous call "
                f"({status['current_tool']}, running for {status['running_for_s']} s) within "
                f"{self.call_timeout:g} s. A dialog may be open in CATIA. Ask the user to close "
                "it, then check catia_status before retrying."
            )
            modified: bool | None = False
        else:
            message = (
                f"{ticket.name} did not finish within {self.call_timeout:g} s and keeps running "
                "inside CATIA; its effect is unknown. A dialog may be open in CATIA. Ask the "
                "user to close it, wait until catia_status reports idle, then inspect the model "
                "before retrying."
            )
            modified = False if ticket.name in READ_ONLY_TOOLS else None
        return failure("CATIA_BUSY_OR_BLOCKED", message, "execute", modified, ticket.name)

    def _run_ticket(self, ticket: _Ticket, arguments: dict[str, Any]) -> CallToolResult | None:
        if not ticket.start():
            return None  # timed out or cancelled while queued: never touch CATIA
        self._current = (ticket.name, time.monotonic())
        try:
            return self._execute_tool(ticket.name, arguments)
        finally:
            self._current = None

    def _execute_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        module = self._tool_router.get(name)
        if module is None:
            if self.read_only:
                return failure(
                    "READ_ONLY_MODE",
                    f"Tool '{name}' is not available: the server runs in read-only mode "
                    "and only exposes inspection and measurement tools.",
                    "validate",
                    False,
                    name,
                )
            return failure("UNKNOWN_TOOL", f"Unknown tool: {name}", "validate", False, name)
        try:
            validate(arguments, self._schemas[name])
        except ValidationError as error:
            return failure("INVALID_ARGUMENT", error.message, "validate", False, name)
        logger.info("Tool call: %s(%s)", name, _preview(arguments))
        stage = "connect"
        try:
            if name not in {"catia_connect", "catia_disconnect"}:
                self.connection.ensure_connected()
                refusal = self._protection_refusal(name, arguments)
                if refusal is not None:
                    return refusal
            stage = "connect" if name == "catia_connect" else "execute"
            before = self._open_documents() if self._tracks(name) else None
            result = module.execute(name, arguments)
            if before is not None:
                self._track_documents(name, before)
            if name in STRUCTURED_TOOLS and isinstance(result, (str, CallToolResult)):
                logger.info("Tool result: %s (structured)", name)
                return structured_success(name, result)
            if isinstance(result, CallToolResult):  # e.g. text plus an image
                logger.info("Tool result: %s (%d content items)", name, len(result.content))
                return result
            if isinstance(result, dict):
                logger.info("Tool result: %s %s", name, result.get("code"))
                return structured_result(result)
            logger.info("Tool result: %s", result[:200])
            return CallToolResult(content=[TextContent(type="text", text=result)])
        except Exception as error:
            logger.exception("Tool failed: %s: %s", name, error)  # noqa: TRY401 -- log preview includes the error message
            code, message = classify_error(error, name)
            unchanged = stage == "connect" or name in READ_ONLY_TOOLS
            return failure(code, message, stage, False if unchanged else None, name)

    def _open_documents(self) -> set[str]:
        docs = self.connection.app.Documents
        return {str(docs.Item(i).FullName) for i in range(1, docs.Count + 1)}

    def _tracks(self, name: str) -> bool:
        return self.protect_open_documents and name in CREATING_TOOLS | {
            "catia_save_document", "catia_close_document",
        }

    def _track_documents(self, name: str, before: set[str]) -> None:
        """Keep the set of own documents in step after a successful call."""
        try:
            after = self._open_documents()
        except Exception:
            logger.exception("Could not read the documents after %s", name)
            return
        if name in CREATING_TOOLS or name == "catia_save_document":
            # new documents, or the new FullName of an own document saved as
            added = after - before
            self._own |= added
            if added:
                logger.info("Own documents: %s", sorted(added))
        if name in ("catia_close_document", "catia_save_document"):
            self._own -= before - after

    def _protection_refusal(
        self, name: str, arguments: dict[str, Any]
    ) -> CallToolResult | None:
        """With protect_open_documents: refuse changing any document this server
        did not create. Fails closed: when the active document cannot be read,
        the change is refused."""
        if not self.protect_open_documents or name in READ_ONLY_TOOLS:
            return None
        app = self.connection.app

        def refuse(message: str) -> CallToolResult:
            return failure("PROTECTED_DOCUMENT", message, "validate", False, name)

        if arguments.get("overwrite"):
            return refuse(
                "overwrite=true is refused with --protect-open-documents: an existing file "
                "may be the user's. Write to a new file name."
            )
        if name == "catia_add_component" and arguments.get("document_name"):
            source = None
            try:
                docs = app.Documents
                for i in range(1, docs.Count + 1):
                    if str(docs.Item(i).Name) == arguments["document_name"]:
                        source = str(docs.Item(i).FullName)
            except Exception:
                source = None
            if source is None or source not in self._own:
                return refuse(
                    f"'{arguments['document_name']}' was not created by this server and is "
                    "protected (--protect-open-documents): it is not added to an assembly. "
                    "Model the part with catia_new_part first."
                )
        if name in PROTECTION_EXEMPT_TOOLS:
            return None
        try:
            active = str(app.ActiveDocument.FullName)
        except Exception:
            return refuse(
                "The active document could not be identified, so nothing is changed "
                "(--protect-open-documents). Create a document with catia_new_part, "
                "catia_new_product or catia_new_drawing."
            )
        if active in self._own:
            return None
        return refuse(
            f"'{active}' was not created by this server and is protected "
            "(--protect-open-documents): it is not changed. Create a new document "
            "(catia_new_part, catia_new_product, catia_new_drawing) or switch to one of "
            "yours with catia_activate_document."
        )

    async def close(self) -> None:
        try:
            await asyncio.get_running_loop().run_in_executor(
                self._executor, self.connection.disconnect
            )
        finally:
            self._executor.shutdown(wait=True)

    async def run(self) -> None:
        logger.info(
            "Starting CATIA V5 MCP Server: %d tools%s",
            len(self._tool_router),
            " (READ-ONLY mode)" if self.read_only else "",
        )
        try:
            async with stdio_server() as (read_stream, write_stream):
                await self.server.run(
                    read_stream, write_stream, self.server.create_initialization_options()
                )
        finally:
            await self.close()


    async def run_http(self, host: str, port: int, token: str | None) -> None:
        from catia_mcp.http_transport import serve

        logger.info("Starting CATIA V5 MCP Server (HTTP): %d tools", len(self._tool_router))
        try:
            await serve(self.server, host, port, token)
        finally:
            await self.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    from catia_mcp.http_transport import DEFAULT_HOST, DEFAULT_PORT

    parser = argparse.ArgumentParser(
        prog="catia-mcp",
        description="CATIA V5 MCP server. Uses stdio by default; --http serves remote agents.",
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help="Serve over Streamable HTTP at /mcp instead of stdio (remote agents, Mac clients)",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port (default 8765)")
    parser.add_argument(
        "--token",
        default=os.environ.get("CATIA_MCP_TOKEN"),
        help="Bearer token required from clients (default: CATIA_MCP_TOKEN env var). "
        "Mandatory when --host is not a loopback address.",
    )
    parser.add_argument(
        "--new-token", action="store_true", help="Print a fresh random token and exit"
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        default=os.environ.get("CATIA_MCP_READ_ONLY", "").strip().lower() in {"1", "true", "yes", "on"},
        help="Expose only inspection and measurement tools; nothing can be created, "
        "modified, saved or exported (also: CATIA_MCP_READ_ONLY=1)",
    )
    parser.add_argument(
        "--protect-open-documents",
        action="store_true",
        default=os.environ.get("CATIA_MCP_PROTECT_OPEN_DOCUMENTS", "").strip().lower()
        in {"1", "true", "yes", "on"},
        help="Change only documents this server created: the user's open documents and "
        "files opened later are never modified, saved over or overwritten "
        "(also: CATIA_MCP_PROTECT_OPEN_DOCUMENTS=1)",
    )
    parser.add_argument(
        "--enable-script-tool",
        action="store_true",
        help="Add catia_run_vbscript (runs VBScript inside CATIA; can change or delete "
        "anything). Never available with --read-only.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.new_token:
        from catia_mcp.http_transport import new_token

        print(new_token())
        return
    if args.http:
        from catia_mcp.http_transport import check_bind

        check_bind(args.host, args.token)
        if args.protect_open_documents and args.enable_script_tool:
            raise SystemExit("--protect-open-documents and --enable-script-tool exclude each other.")
        if args.enable_script_tool and os.environ.get("CATIA_MCP_ALLOW_SCRIPT_HTTP") != "1":
            raise SystemExit(
                "--enable-script-tool over --http lets any client holding the token run code "
                "on this machine; set CATIA_MCP_ALLOW_SCRIPT_HTTP=1 to accept that."
            )
        server = CATIAMCPServer(
            args.read_only,
            enable_script=args.enable_script_tool,
            protect_open_documents=args.protect_open_documents,
        )
        asyncio.run(server.run_http(args.host, args.port, args.token))
        return
    if args.protect_open_documents and args.enable_script_tool and not args.read_only:
        raise SystemExit("--protect-open-documents and --enable-script-tool exclude each other.")
    server = CATIAMCPServer(
        args.read_only,
        enable_script=args.enable_script_tool,
        protect_open_documents=args.protect_open_documents,
    )
    asyncio.run(server.run())


if __name__ == "__main__":
    main()
