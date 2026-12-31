# Changelog

## v0.1.0-alpha (unreleased)

- Visual workflow editor with typed data ports, event connections, validation, parameter editing, and workflow save/load.
- Finite and continuous runs, synchronous and asynchronous nodes, explicit execution and publication controls, completion events, and independent clocks.
- Headless CLI and live node states, statistics, previews and logs in the editor.
- Python SDK for independent extensions, with local and Git installation, dependency plans, user approval, system prerequisite checks and lock export.
- MIT license.
- Five bundled workflows and user, timing and SDK documentation.
- Malformed extension manifests are reported without blocking startup; invalid linked paths in local lock data no longer prevent startup. The installer restricts Git transports and uses wheel-only dependency installation; headless JSON output keeps built-in Display messages on stderr.

Python package/API version: `0.1.0a0` (PEP 440). Workflow schema stays at version `1`; the existing `0.1.0` extension compatibility baseline is unchanged.
