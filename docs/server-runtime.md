# Serialized CATIA execution

MCP requests enqueue work on one persistent STA thread. Connection initialization,
tool execution and connection cleanup use that same thread. `catia_status` is
answered by the event loop itself and never waits for, or touches, that thread.

Server-boundary failures return an `ok/code/operation_id/tool/message/data/effects/
diagnostics/warnings/recovery` envelope as both structured content and indented
JSON text, with MCP `isError=true`. Input validation failures do not access COM.
Missing Automation methods retain the guidance about release availability,
pywin32 cache and workbench licences in `message`. COM errors are decoded into
the CATIA description, source and HRESULT. Exceptions include their message and
traceback in the log (`%LOCALAPPDATA%\catia-mcp\catia_mcp.log` or
`CATIA_MCP_LOG`).

An ordinary error affects one call. Correct the input or inspect CATIA, then call
again; it does not require restarting the server. A cancelled client request does
not stop an already queued or executing COM operation. The worker completes it
before starting another call. Cancellation does not establish model rollback;
inspect the model before repeating a write.

There is no global unknown-session latch in this runtime change. It does not
introduce CAA tools, binaries, dependencies or native delivery-state handling.
CAA-specific indeterminate writes and recovery belong to the separate adapter.

Each call has a time limit (`CATIA_MCP_CALL_TIMEOUT`, default 100 s, `0` turns
it off) counted from the moment it is queued. When it expires the client gets
`CATIA_BUSY_OR_BLOCKED`: a call that had not started yet is dropped and never
reaches CATIA; a call that had started keeps running inside CATIA (COM calls
cannot be cancelled) and its effect is unknown. A blocking CATIA dialog is the
usual cause. Close the dialog; if CATIA cannot recover, terminate CNEXT and
restart MCP. Save, export and capture run with `DisplayFileAlerts` off and never
write over an existing file unless `overwrite=true`, which removes the most
common dialog.

Install and run the offline regressions:

```sh
python -m pip install -e ".[dev]"
python -m pytest tests test_server.py -q
```

Windows CI runs this command on Python 3.10 and 3.12. Local tests use COM doubles
for thread ownership, serialization, errors and cancellation; they do not prove
live CATIA method behavior.
