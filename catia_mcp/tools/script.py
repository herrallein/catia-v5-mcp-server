"""Optional escape hatch: run a VBScript function inside CATIA.

Off by default. The server registers it only when started with
--enable-script-tool, and never in read-only mode: a script can do anything
the CATIA automation API can, including saving or deleting files.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from catia_mcp.connection import CATIAConnection

SCRIPT_TOOL = "catia_run_vbscript"
_VBSCRIPT = 0  # CATScriptLanguage: catVBScriptLanguage


def _plain(value: Any) -> Any:
    """COM return values as JSON: arrays to lists, other objects to text."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return str(value)


class ScriptTools:
    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": SCRIPT_TOOL,
                "description": (
                    "Run a VBScript function inside CATIA (SystemService.Evaluate) for automation "
                    "the other tools do not cover. Last resort: prefer a dedicated tool, which "
                    "checks its result. The code must define the function named by "
                    "function_name; CATIA is the global application object. Arguments are "
                    "passed in order; the return value (number, text, array) comes back as "
                    "JSON. This is arbitrary code execution on the user's machine (VBScript can "
                    "also reach the file system and other programs): say what the script does "
                    "before running it and verify the model afterwards. Never use MsgBox, "
                    "InputBox or endless loops: they block CATIA and the server."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "code": {
                            "type": "string",
                            "description": "VBScript source defining the function, e.g. "
                            "'Function Main(n)\\n Main = CATIA.Documents.Count + n\\nEnd Function'",
                        },
                        "function_name": {
                            "type": "string",
                            "description": "Function to call (default Main)",
                            "default": "Main",
                        },
                        "args": {
                            "type": "array",
                            "description": "Arguments: numbers, text or booleans",
                            "items": {"type": ["number", "string", "boolean"]},
                            "default": [],
                        },
                    },
                    "required": ["code"],
                },
            }
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        if tool_name != SCRIPT_TOOL:
            raise ValueError(f"Unknown script tool: {tool_name}")
        code = arguments["code"]
        function = arguments.get("function_name") or "Main"
        if not re.match(r"^[A-Za-z_]\w*$", function):
            raise ValueError(f"function_name must be a VBScript identifier, got {function!r}")
        pattern = rf"^\s*(Public\s+|Private\s+)?(Function|Sub)\s+{re.escape(function)}\b"
        if not re.search(pattern, code, re.IGNORECASE | re.MULTILINE):
            raise ValueError(f"The code does not define Function {function}")
        if re.search(r"\b(MsgBox|InputBox)\b", code, re.IGNORECASE):
            raise ValueError(
                "MsgBox and InputBox open a dialog that blocks CATIA and the server; "
                "return the value instead."
            )
        self.conn.ensure_connected()
        # a script may activate documents on purpose, so the raw call is kept
        result = self.conn.app.SystemService.Evaluate(
            code, _VBSCRIPT, function, list(arguments.get("args") or [])
        )
        self.conn.refresh_display()
        return json.dumps(
            {"function": function, "result": _plain(result)}, ensure_ascii=False, allow_nan=False
        )
