# Security policy

QUANTA is an early alpha for a trusted user on their own machine. It is not a service for untrusted users or a security boundary between extensions.

## Report a vulnerability privately

Use the [repository's private vulnerability reporting page](https://github.com/LongToeBoy/QUANTA/security/advisories/new) once it is enabled. If the page is unavailable, ask a maintainer for a private reporting channel without posting vulnerability details or credentials in a public issue. Include the revision, platform, impact and affected component. The repository owner should enable private reporting before publication.

## Defaults at a glance

The protections below make sure nothing powerful happens by accident (opening a file, loading an example, a typo in a host name). They are not a defence against an extension you chose to install or code you chose to trust.

| Area | Default | What needs an explicit decision |
|---|---|---|
| Editor and API server | binds to `127.0.0.1`; browser requests whose `Origin` is not a local host are refused | `quanta serve --host <address>` (prints a warning: the API has no authentication) |
| Extensions | only extensions in the configured folders load | installing one: the reviewed plan lists code location and Python packages first |
| Python Code, Execute Command, Start Process | refused until trusted | trusting the exact content; any edit makes it untrusted again |
| Filesystem (files, SQLite, recording, audio and video files) | relative paths resolve against `settings.files.base_directory` or the working folder | nothing: paths are as powerful as your account; destructive nodes have guards |
| Hardware (serial, USB and HID, audio, cameras) | nothing opens until a node runs; `sim://` devices need no hardware | opening a real device by name |
| Network listeners (TCP, UDP, WebSocket, HTTP) | bind to `127.0.0.1` | a non-local `host`, which is logged and counted as `exposed_listeners` |
| Secrets | workflows store secret names only | values come from `QUANTA_SECRET_<NAME>` or `.quanta/secrets.json` |

## Trust boundaries

- Extensions are arbitrary Python running inside QUANTA with your account permissions. They can access files, the network, process memory and credentials. Only inspect and install extensions and package sources you trust. Dependency plans are not code reviews or isolation.
- The default server binds to loopback (`127.0.0.1`). The API does not authenticate clients. Origin checks are not authentication. Do not expose it through a network bind, proxy, tunnel or public port. Other local processes with access to the port must be trusted too.
- Use `QUANTA_SECRET_<NAME>` environment variables when possible. Non-alphanumeric characters in a secret name become underscores, and the resulting suffix is uppercased. The local `.quanta/secrets.json` fallback is plaintext. Keep both out of version control. Do not put secrets in ordinary parameters, workflows, source URLs, lock exports, logs or screenshots. QUANTA does not scrub arbitrary extension output.
- Python packages share one environment. Use a project virtual environment. The manager uses wheels rather than building packages from source, refuses direct URL requirements, and runs Git only over standard transports (https, http, ssh, git, file) with remote helpers refused. A missing Python dependency becomes that extension's load error without stopping the core or other extensions. Approval is required for installation, but installed dependency and extension code can run in your environment. Trust sources before even requesting a plan: planning may fetch repositories and retrieve package metadata. System prerequisites are never installed by QUANTA.
- The Python Code node runs workflow code in the QUANTA process. It is not sandboxed. Workflows with code need explicit trust before they run (dialog in the editor, `quanta run --trust` headless); trust covers the exact code, parameters and ports and is stored in `.quanta/trust.json`. Read code from shared workflows before trusting it. The fingerprint is a SHA-256 of node type, parameters and interface, so changing one character needs approval again.
- Subprocesses (`quanta-process`): Execute Command and Start Process run programs with your permissions and need the same explicit workflow trust as code. Arguments are passed directly, without a shell, unless shell mode is switched on; in shell mode the command is a fixed parameter and data inputs cannot be appended to it.
- Filesystem (`quanta-files`, `quanta-sqlite`): nodes can read, write and delete anything your account can. There is no sandbox or allow-list; `settings.files.base_directory` only resolves relative paths and does not confine absolute ones. File Move and File Delete run only on an explicit `@exec` event (or a deliberate `timing.auto`), refuse filesystem roots, the home, working and base folders and any folder containing them, and folders need `recursive`. Writes and copies do not overwrite unless asked. Review shared workflows for absolute paths before running them. Recordings store values through registered type serializers (JSON, base64 bytes, NumPy arrays as raw little-endian buffers with dtype and shape) and never pickle, so loading a recording from someone else does not execute code.
- Hardware (`quanta-serial`, `quanta-usb`, `quanta-audio`, `quanta-video`): nodes talk to devices your account can open. Microphone and camera nodes record whatever the device picks up, and Video File Read and Camera Open accept stream URLs, which makes a network connection. Writing to an instrument or a microcontroller can have physical effects. QUANTA never installs or replaces operating-system drivers and never changes device permissions; doing that is up to you. USB nodes detach a kernel driver only when `detach_kernel_driver` is set (Linux). Devices are closed when the run ends, fails or is cancelled. This release was tested with simulated backends only; see the [extension catalog](docs/EXTENSIONS.md).
- Network (`quanta-network`): TCP, WebSocket and HTTP listeners bind to `127.0.0.1` unless a node sets another host; that exposure is logged and counted. Listener tokens are optional and travel in clear text without TLS; the HTTP Listener also limits body size, pending requests and response time and can use TLS with your certificate and key. HTTP Request limits response size and redirects. The HTTP Listener is a separate server and never exposes the QUANTA API. Treat every received message as untrusted input.
- Live resources (processes, connections, devices) opened by a run are closed when it ends; a detached process (`on_stop = detach`) keeps running on purpose.
- Cancellation is cooperative for synchronous workers. A blocked node can delay shutdown. Disabling an extension removes its registrations, not its already-imported modules or arbitrary side effects.
