# Changelog

## v0.1.0-alpha (unreleased)

- Visual workflow editor with typed data ports, event connections, validation, parameter editing, and workflow save/load.
- Finite and continuous runs, synchronous and asynchronous nodes, explicit execution and publication controls, completion events, and independent clocks.
- Headless CLI and live node states, statistics, previews and logs in the editor.
- Python SDK for independent extensions, with local and Git installation, dependency plans, user approval, system prerequisite checks and lock export.
- MIT license.
- `quanta-string` extension: 22 string nodes (Strings category).
- `quanta-http` extension: HTTP Request node built on httpx (async, one client per node).
- Dynamic node interfaces: add, remove, rename and retype ports per instance with stable ids, conflict handling and backward-compatible files.
- `quanta-code` extension: Python Code node with code editor, template generator, sync or async `process`, per-run state, output validation and tracebacks. Not sandboxed; workflows need explicit trust (`quanta run --trust`).
- Visual groups, subgraphs (convert, open, breadcrumbs, interface and exposed parameters, expand, nesting) flattened before compilation, and reusable versioned composites in the palette.
- Example `example-http-price-feed.json` combining String, Realtime Clock, HTTP Request, Python Code and Display in a subgraph.
- Five bundled workflows and user, timing and SDK documentation.
- Malformed extension manifests are reported without blocking startup; invalid linked paths in local lock data no longer prevent startup. The installer restricts Git transports and uses wheel-only dependency installation; headless JSON output keeps built-in Display messages on stderr.
- Six general-purpose extensions: `quanta-math` (arithmetic, trigonometry, rounding, clamp, interpolation, map range, conversion), `quanta-logic` (boolean logic, comparisons, event AND/OR, counter, debounce, gate, router, select, switch, mux and demux), `quanta-state` (FIFO, LIFO, rolling buffer, batch collector, rate limiter, change, threshold and edge detectors, register, sample and hold, previous value, delay, counter, accumulator), `quanta-collections` (list and dictionary nodes), `quanta-serialization` (JSON, CSV, MessagePack) and `quanta-binary` (bitwise operations, bytes, hex, Base64, CRC and checksums, struct pack and unpack, integer conversion, byte order).
- Generic ports: `TypeVar` and `$T` port types, bound per instance from connections or a `type` parameter, with resolved types in the validation report and on the editor's ports.
- Node aliases and `Node.migrate`: renamed or moved node types keep loading, including inside subgraphs. `json` and `type` parameter kinds.
- Duplicate nodes joined: the demo Constant, Add, Multiply, To Float, Delay and Counter and the timing Gate, Barrier, Event Counter and Sample are now aliases of their `quanta.math`, `quanta.logic` and `quanta.state` counterparts. Bundled workflows use the new identifiers; older files load unchanged.
- Buffers, detectors and accumulators take a value arriving in the same activation as a pop, clear, flush or reset event before handling the event, so nothing is lost silently.
- Live resources: `Resource` handles for processes, connections and devices, registered as subtypes of `core.resource`, shared by reference, never serialized. The opening node owns a handle (`context.own`); owned handles are closed when the run ends, newest first. `use()` serializes operations, `invalidate()` closes a handle after a device failure, and using a closed handle fails the node.
- Streaming nodes (`streaming = True`, `context.stream`): background tasks that keep emitting after `process()` returns, in realtime mode, with errors reported through the node.
- `quanta-process`: Execute Command, Start Process with streamed stdout and stderr, Process Input, Status, Wait, Stop and Environment Variable. Direct argument lists by default; shell mode is opt-in. Needs workflow trust.
- `quanta-files`: read, write and append text and binary files (atomic writes), exists, information, directory list and create, copy, move, delete, path join and split, and File Watch. Relative paths follow `settings.files.base_directory`. Move and Delete run only on an explicit event.
- `quanta-sqlite`: Open and Close Database, Execute SQL (parameters or script), Query, Insert, Update and Delete Rows, Begin, Commit and Rollback on a shared connection.
- `quanta-serial` (pyserial): list, open, configure, read, read line, Receive Stream (chunks, delimiters or synchronized frames), write, flush, status and close, plus simulated `sim://echo`, `sim://telemetry` and `sim://lines` devices.
- `quanta-usb` (optional pyusb and hidapi): USB discover, information, open, read, write, control transfers and close; HID discover, open, read, write, feature reports and close.
- `quanta-network`: TCP Connect, Listen, Receive Stream, Read, Send and Close with chunk, delimiter, fixed-frame and length-prefixed framing; UDP Open, Send, Receive Stream and Close; WebSocket Connect, Listen, Receive Stream, Send and Close; HTTP Listener and HTTP Response (per-request handles, so concurrent requests never mix; 504 on timeout); MQTT Connect, Publish, Receive Stream and Disconnect. Listeners bind to localhost by default; optional bearer tokens and TLS.
- Resource and stream robustness: closing a handle while another thread uses it defers the native release until that operation ends (after `interrupt()`); a cancelled run that still has blocked node threads after 3 s closes its resources to unblock them; a stream opened after its activation finished (from a callback) starts instead of hanging the run; stream emissions start only after the activation's own results are delivered; resources owned after the run closed them are closed at once; cancel hooks reach streaming nodes in any state.
- Fixes from review: File Delete refuses the home, working and base folders and their parents; File Move with overwrite restores the destination when the move fails; File Copy replaces a folder instead of merging; atomic writes use unique temporary files and remove them on failure; Execute Command kills the whole process tree on timeout or cancel; every Process Output reader receives the bounded backlog; USB Open undoes a partial claim, argument errors no longer close the device, and transfer timeouts are at least 1 ms; Open Database closes the connection when a PRAGMA fails and escapes `%` in paths; Serial Receive ends with `closed` when the port is closed mid-read.

Python package/API version: `0.1.0a0` (PEP 440). Workflow schema stays at version `1`; the existing `0.1.0` extension compatibility baseline is unchanged.
