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

Python package/API version: `0.1.0a0` (PEP 440). Workflow schema stays at version `1`; the existing `0.1.0` extension compatibility baseline is unchanged.
