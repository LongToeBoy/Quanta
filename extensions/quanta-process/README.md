# quanta-process

Run programs from a workflow. Standard library only. Capability: `subprocess`.

**Trust.** Execute Command and Start Process declare `executes_code`: a workflow that uses them
needs explicit trust before it runs (the editor asks; headless: `quanta run --trust`). They run
with your account's permissions.

## Nodes (System/Processes)

| Node | Identifier | What it does |
|---|---|---|
| Execute Command | `quanta.process.execute` | Runs a command to completion: stdin in; stdout, stderr, stdout_bytes, exit_code, duration, timed_out out. `timeout`, `check` (fail on a non-zero exit). Cancelling the run kills it. |
| Start Process | `quanta.process.start` | Starts a persistent process and publishes a `quanta.process.handle`. `on_stop`: terminate (then kill after `stop_timeout`), kill or detach when the run ends. |
| Process Input | `quanta.process.write` | Writes a string or bytes to stdin; `newline`, `close` (end of input). |
| Process Output / Process Error | `quanta.process.stdout` / `quanta.process.stderr` | Streaming readers: emit each line (or chunk) as it arrives, fire `received`, then `closed` at end of stream. |
| Process Status | `quanta.process.status` | running, pid, exit_code. |
| Wait for Process | `quanta.process.wait` | Waits (with a timeout) for the exit code. |
| Stop Process | `quanta.process.stop` | terminate or kill now. |
| Environment Variable | `quanta.process.env` | Reads a variable of the QUANTA process, with a default. |

## Commands

By default the executable is run directly with an argument list (no shell, so no quoting or
injection issues); it is looked up on `PATH`. Shell mode is opt-in: set `shell` and write the
whole `command`; the `arguments` input is then refused, so data cannot be pasted into a shell
line. `working_directory` and `environment` (merged into the inherited one, or replacing it when `inherit_environment` is
off; a `null` value removes a variable) are inputs or parameters.

## Output buffering

stdout and stderr are read from the moment the process starts. The most recent 4 MB are kept
and replayed to every reader when it subscribes, so a second reader also sees earlier output;
each reader then has a bounded queue, and when it falls behind the oldest chunks are dropped and
counted (`dropped_chunks`). Kill (Stop Process, `on_stop = kill`, Execute Command timeouts and
cancellation) ends the whole process tree, including the children of a shell.

## Limitations

Programs that buffer their output when not attached to a terminal (Python without `-u`,
many C programs) emit nothing until they flush. No pseudo-terminal support. On Windows,
terminate means `TerminateProcess`; child processes of the started process are not killed.
