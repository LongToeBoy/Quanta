# QUANTA execution timing

Data and execution are separate. The engine defines delivery order; the workflow author decides when nodes should run and when their outputs should become visible.

## 1. Two kinds of ports

| | Data ports | Event ports |
|---|---|---|
| Declared with | `Input`, `Output` | `EventInput`, `EventOutput` |
| Carries | the latest published value (any Python object, no copy) | discrete occurrences (`Event`) |
| Fan-in | one connection per input | any number of connections (merged in delivery order) |
| UI | round socket, colored by type | diamond socket, orange for declared ports and purple for control ports |

Every node also has **implicit control ports**, named with a leading `@` so they cannot clash
with declared ports:

* `@exec` (event in): the execution trigger.
* `@publish` (event in): the publication trigger.
* `@done` (event out): fires after an activation completes and its outputs are published.
* `@error` (event out): fires after an activation fails.

A clock tick, a completion event and a custom event output are the same kind of thing. Any
event output can drive any event input.

## 2. Activations

An **activation** is one execution of `process()`. Its *cause* is one of:

* an event arriving on `@exec`,
* an event arriving on a declared event input (`ctx.event.port` names it),
* new data, under the node's automatic policy,
* the run start, for automatic nodes with no data inputs.

**Automatic policy.** It applies only while `@exec` is not connected, and is declared on the
class with `auto = ...`. A workflow instance can override it in `timing.auto`.

* `all_new` (default when the node has data inputs): activate when every connected required
  input has a value published since this node's previous activation.
* `any_new`: activate when at least one connected input is new and every required input has
  a value.
* `once` (default when the node has no data inputs): activate once at run start.
* `never` (default when the node declares event inputs): activate only on events.

**Automatic-execution switch.** Each node instance has `auto_run` (workflow field; missing or
`null` means on in the engine). Off disables *autonomous* execution only, never reaction:

* An Off node does not start by itself: no `once` start at run start, and no run merely because its inputs
  are populated.
* Explicit events (`@exec`, `@publish`, declared event inputs) activate it whatever the switch says.
* When an upstream node publishes fresh data and the Off node's required inputs are then satisfied, it becomes
  eligible and runs, exactly as an On node would; the cascade continues transitively. So
  `Clock -> @exec Random -> Multiply -> Display` runs completely per tick with every node Off.
* On keeps its policy: it also starts at run start and is requested as soon as it has inputs. Sources (clocks,
  devices) emit whatever their switch says.

Execution needs a trigger: fresh data on a port (or an event). Inputs that stay populated never re-run a node.
A node with several data inputs runs when at least one input is fresh and no other non-constant input is stale while
its producer can still publish (it waits for that value instead of pairing it with old data). Inputs of a diamond
must derive from the same upstream run: an ancestor that reaches two inputs through different paths may not
appear at two different versions, so a join runs once per upstream run and never mixes generations. Constants
(nodes with nothing upstream) are reused as often as needed. Loops (data cycles) are exempt from this lineage check.

*Requests that cannot be served.* An automatic request (an On node asked to run at Run or when switched On) and an
explicit `@exec`/event request are real requests to execute. If a required input has no value:

* no upstream producer is running or scheduled: a **dependency error**. The node enters the error state and emits
  `@error`, with a message naming the missing ports and their upstream sources. Inactive producers are never
  run on the node's behalf;
* an upstream producer is running or scheduled: the request waits (one request at most; a newer one replaces it) and
  runs when the input arrives, or fails as above if the producers finish without delivering it;
* data arriving passively into an Off node with other inputs still missing: the node waits, with no error;
* inputs present, including configured constants and defaults/optional inputs: the node runs normally.

The switch is independent of `disabled` and can be changed during a run (`Run.set_auto_run`,
`POST /api/runs/{id}/auto_run`, event `node_auto`). Turning it on makes the autonomous request for data not yet
consumed; consumed data does not run again.

**Input latching.** The data inputs are snapshotted when the activation is *created*, not when
it starts running. The snapshot holds references to values, not copies. When an event activates
a node whose required inputs have no value yet, the activation is skipped and counted as
`not_ready`. It never waits silently.

**Publication.**
1. When `process()` returns, its outputs are committed to the output slots in one step.
2. Only after that are its events (`ctx.fire(...)`, then `@done`) delivered.
3. If `@publish` is connected, the results are held instead. A `@publish` event commits the
   most recent held results, and `@done` follows. Results that were never published are
   counted as `superseded`: those replaced by a newer result, plus the one still held when the
   run ends. So `executions = published + superseded` for a node with `@publish` connected.

The engine guarantees: **every value an activation published is visible before any event it
emitted is delivered.**

**Returning less.** An activation may return a subset of its outputs. Only those slots update,
so downstream `all_new` consumers wait. That is the gating primitive.

For example, a clock can trigger a producer while its completion triggers the consumer:

```text
Clock.tick --event--> A.@exec
                      A.value --data---> B.input
                      A.@done --event--> B.@exec
```

To sample the latest result on another clock instead, connect that clock to `B.@exec`.
To control publication independently, connect another event to `A.@publish`. `B` sees the
new value only after publication. An Event AND node (`quanta.logic`, formerly the timing Barrier)
can combine arrivals from two clocks before triggering downstream work; it does not imply that
their timestamps or ticks match (see section 12).

## 3. When a node is busy

"Busy" means the node already has an activation running or queued. `timing.busy` sets the
policy per instance:

| Policy | Behavior | Counters |
|---|---|---|
| `queue` (default) | FIFO of `timing.queue_size` (default 16). When full, the deliverer waits: backpressure. | `queued` |
| `drop` | Discard activations that arrive while busy. | `dropped` |
| `latest` | Keep only one pending activation; a newer one replaces it. | `dropped` |
| `parallel` | Up to `timing.max_parallel` activations at once. Only for classes with `concurrent_safe = True`. | |

Stateful nodes default to non-concurrent execution, and validation rejects `parallel` for them.

In deterministic mode, all activations created for one node in a delta cycle arrive together,
and the first one finds the node idle. So `drop` runs the first and drops the rest; `latest`
runs the first and the last; `queue` runs up to `1 + queue_size` in order and defers the rest,
with their snapshots, to the next delta cycle (backpressure without blocking); `parallel` runs
them all, at most `max_parallel` at once.
Backpressure inside a feedback loop can deadlock; that is the workflow author's responsibility,
and the inspector shows the full queue.

## 4. Metadata

Every published value and every event carries metadata. Payloads are never wrapped or copied:
`inputs["x"]` is the producer's object itself. Metadata travels beside it.

```
seq      global, strictly increasing per run (defines the order of everything)
time     time of the cause (virtual or wall seconds, set by the source). Deterministic mode
         never reads the wall clock: without a source time, it uses the current virtual time
         (0.0 before the first emission)
domain   clock-domain id (by default, the source node id), or None if mixed
tick     tick index within the domain, or None
source   producing node and port
cause    seq of the event that caused the activation
```

* An activation inherits `time`/`domain`/`tick` from its cause.
* A data-driven activation inherits them only when every latched input agrees on
  `(domain, tick)`. Otherwise `domain` and `tick` are `None`, and, if any input carries a domain,
  the activation counts as a `domain_crossing` (two domains, or one domain at different ticks).
* Nodes read per-input metadata through `ctx.meta(port)`. Matching ticks, timestamps or FIFO
  consumption is the job of ordinary extension nodes built on this metadata.

## 5. Sources and clocks

A **source** is a node that overrides `async def generate(self, ctx)`. It runs for the whole
run and calls `await ctx.emit(outputs={...}, events=[...], time=..., tick=...)`. Each emit is
committed like an activation: data first, then events. A source's `@done` fires once, when
`generate()` returns (for example, when a replay reaches the end of its data). Each source declares `time_domain`:

* `virtual`: time comes from the data or a counter, never from the wall clock. Virtual,
  historical-replay and derived clocks are virtual sources.
* `realtime`: emission times follow the wall clock or external input. Real-time and
  external-event clocks are realtime sources.

Clocks are ordinary nodes shipped by an ordinary extension (`quanta.timing`): Virtual Clock,
Step Clock, Realtime Clock, Accelerated Clock, Manual Trigger and Divider. Event combination and routing (Event AND, Event OR,
Gate, Router, Event Counter, Debounce) live in `quanta.logic`; the old `quanta.timing.barrier`,
`.gate`, `.event_counter` and `.sample` identifiers still load, as aliases. A tick is just an event with a
`tick` index; no tick maps to a fixed amount of physical time. Several clocks in one workflow are
independent domains.

**Virtual time versus accelerated time.** Virtual Clock and Step Clock are virtual sources
with control events (`pause`, `resume`, `step`, `advance`, `advance_to`, `reset`,
`set_rate`). In deterministic mode each emit returns only after its consequences are
processed, so the next tick never overtakes downstream work, asynchronous nodes included. A
source's `process()` (control events) and `generate()` share the event loop, so they share state
without locks. One core addition was needed: `await ctx.wait_for(asyncio_event, timeout)`.
In deterministic mode the scheduler picks the earliest proposed emission and holds every source
back until all live sources have proposed one, so a paused clock waiting on a plain
`asyncio.Event` would hold back all other sources forever (and `run_sync` would never return).
A source inside `wait_for` is marked waiting and skipped; when an event is delivered to it the
mark is cleared and the scheduler expects its next proposal again. A run whose sources all
wait, with nothing pending, is quiescent and ends (unless `until = cancelled`). Replay in
`quanta.recording` uses the same mechanism for pause and single steps. Accelerated Clock is a realtime source: it emits accelerated virtual
timestamps on a fast wall-clock schedule and does not wait for downstream work. For
completion-driven advancement wire the last node's `@done` to Step Clock's `step`, or to
Accelerated Clock's `ack` with `sync = ack`. Validation reports such loops as `event_cycle`
warnings; they are intended. The quanta-time README lists which operations use the wall
clock, the monotonic clock and virtual time.

**Missed ticks.** A realtime clock that falls behind follows its own `missed` parameter (`skip`
or `catch_up`) and reports `missed_ticks`. The core never retimes events.

**External input.** `run.send_event(node, port, payload)` delivers an event from outside the
run (the UI's manual-trigger button, an API call). It lets runs that wait on external input stay
alive (`until="cancelled"`).

## 6. Run modes

`settings.timing.mode` is `auto` (the default), `deterministic` or `realtime`. In `auto`, the
mode is `deterministic` when every active source is `virtual`, and `realtime` otherwise. The
resolved mode is reported in `run_started`.

### Deterministic: discrete events plus delta cycles

1. Every source proposes its next emission. The engine takes the one with the smallest
   `(time, source order, source seq)`, where source order is the node order in the workflow
   file. A source cannot get ahead: it stays blocked until its emission has been processed.
2. The emission's consequences are processed in **delta cycles**:
   * Deliver every pending event (in `seq` order) and every data-driven readiness check.
     Snapshot inputs.
   * Run all activations created in this cycle. Different nodes may run concurrently;
     activations of the same node run one after another in `seq` order.
   * Commit every result in canonical order: by node order in the workflow file, then
     activation order. New `seq` numbers are assigned here, which makes them reproducible.
   * Repeat until a cycle creates nothing. Then the emission is quiescent.
3. Within a delta cycle no node can observe another node's partial state, because commits
   happen only at the cycle's end. Example: nodes A and B both triggered by tick *t* each read
   the other's tick *t-1* output. For B to see A's tick *t* output, wire `A.@done -> B.@exec`.
4. **Simultaneous events** (equal `time`) are ordered by source order, then seq. A data-driven
   node whose inputs update several times in one cycle activates once (coalesced).
5. **Clock-domain crossings** are the same in both modes: latest published values plus
   metadata.

The scheduler preserves canonical ordering for the same graph and source emissions. Repeatable values and event traces also require deterministic node logic, source inputs and external triggers. Unseeded randomness, external I/O and live edits are not automatically replayed.

### Realtime

Emissions are processed as they arrive. Activations commit when they complete. Ordering
guarantees: the data-before-event rule; per-node FIFO for `queue`; one atomic commit per
activation (the event loop is single-threaded). **Late results** keep the tick metadata of their
cause, and nothing is discarded automatically. An extension can drop stale data by checking
`ctx.meta`.

## 7. Run end

A run ends when:

* it is quiescent (no pending events, no running or queued activations) and every source has
  returned (`until="quiescent"`, the default), or
* it is cancelled, or
* `max_activations` is exceeded (reported as cancelled, with the reason), or
* `fail_fast` triggers. It stops the run at once, without waiting for the delta cycle to end.

An ordinary graph without clocks behaves like a classic finite dataflow run: each source runs
once, values flow downstream, and the run ends. A workflow with an infinite realtime clock runs
until cancelled. That is continuous execution.

When the run ends, nodes that never activated because an upstream node failed or is disabled
are reported as `cancelled` with the reason. This propagates transitively: a node whose
upstream never ran for that reason is cancelled too.

**Cancellation and threads.** Cancellation is cooperative. An async `process()` is cancelled
at its next await. A `process()` running in a worker thread cannot be interrupted: the engine
calls the node's `cancel()` hook and then waits for the thread to return before it reports the
run as finished and before `teardown()` runs. Long-running thread nodes should poll
`ctx.cancelled`.

**Control after the end.** `Run.cancel()` after the run has finished is a no-op.
`Run.send_event()` raises `RunFinished` (the server answers 409). Events sent before
`execute()` are queued and delivered when the run starts.

## 8. Object lifetimes

An output slot holds its latest value until the next publication replaces it, or until the run
ends. A queued activation holds its snapshot until it finishes. Memory is therefore bounded by
one value per output port, plus the in-flight snapshots, plus the queues (which are bounded).
In pure dataflow pipelines, the engine also releases a slot early once every consumer has
consumed it, but only when no consumer could read it again: each consumer is `all_new`, the
port is one of its trigger (required) inputs, and it has no event inputs. Optional inputs, and
consumers with `@exec` or event inputs, keep the slot alive.

## 9. Cycles

* A data cycle needs a `state_boundary` node: a node whose data inputs never cause an activation
  in the same instant. The Delay node (`quanta.state.delay`, formerly `quanta.demo.delay`) is one: it has `auto = "never"`, and each `@exec` publishes
  the value it latched, which is the loop's previous result (see `workflows/demo-feedback.json`). Without one, validation reports `instantaneous_cycle`
  as an error. A node is a boundary only while its effective `auto` is `never`: overriding
  `timing.auto` on a Delay removes the boundary, and validation reports the cycle.
* An event cycle (`A.@done -> B.@exec -> A`) can be intentional, for example a gated loop.
  Validation reports it as the warning `event_cycle`.

## 10. Observability

Per node:
* state, executions, rate, last and total duration
* latency (cause time to commit)
* queue depth and maximum
* dropped, not_ready, superseded, domain_crossing
* custom counters (`ctx.count(name)`)
* latched input metadata

The engine emits `node_state`, `node_stats` (throttled), `node_log`, `node_publish` and
`run_finished` events.

## 11. Subgraphs

Subgraphs are an editing structure. They are flattened into ordinary nodes before
compilation, so everything in this document applies to the flat graph:

* A subgraph boundary adds no barrier, latency, queue, implicit `@exec`/`@done` or delta
  cycle. A flat workflow and the same workflow wrapped in a subgraph produce the same results
  in the same order (tested in `tests/test_subgraph.py`).
* Engine control ports cannot cross the boundary. Connect `@exec` and `@done` to inner nodes
  inside the definition, or expose a declared event port.
* Every instance has its own node objects and state, also when several instances share one
  definition.
* A cycle through a subgraph is the same cycle in the flat graph and needs the same state
  boundary.
* Observability uses flat ids (`<instance>/<inner>`). The editor aggregates them on the
  collapsed node: combined state, total executions and failures.

## 12. Multi-event synchronization and buffer policies

The engine never merges, aligns or drops events on its own. Synchronization and buffering are
ordinary nodes, so the policy is always visible in the graph:

* **Event AND** (`quanta.logic.event_and`) fires once every input has received an event since
  its last firing. The payload maps each input to its latest payload. A second event on the
  same input before the others arrive replaces the first and is counted as `extra`. The output
  keeps the clock domain and tick only when all inputs carry the same ones; otherwise it has
  none. Arrival is the only condition: Event AND does not compare timestamps.
* **Event OR** forwards every event from any input. **Event Counter**, **Event Debounce**,
  **Conditional Event Gate** and **Event Router** count, thin, gate and route events.
* **Sample and Hold** and **Register** (`quanta.state`) latch data on an event, which is the usual way to read a value produced on one clock from another clock.
* **FIFO Queue** and **LIFO Stack** take `capacity`, `overflow` (`drop_oldest`,
  `drop_newest` or `error`) and `underflow` (`ignore` or `error`). Every discarded item is
  counted, and the counters appear in the runtime inspector.
* **Rolling (Ring) Buffer** keeps the last `capacity` values and publishes the window after
  every value, once full, or only on `read`. **Batch Collector** publishes non-overlapping
  batches and never drops. **Rate Limiter** drops values that arrive within `interval` and
  counts them; it uses value timestamps, which are virtual in simulated runs.

Within one activation, these nodes take a new data value before handling the event that
arrived with it. A value pushed and popped in the same activation is therefore popped, not
lost, and an accumulator reset in the same activation as a new value restarts from `initial`
and then adds that value. A latched input counts as new only when its sequence number changed
since the previous activation.

## 13. Streaming and performance conventions

Hardware, processes and networks produce data continuously and sometimes faster than the graph
consumes it. QUANTA does not reinterpret connections for this: a data connection still carries
the latest value and an event still triggers one activation. Buffering is explicit, in one of
three places, and every discarded item is counted.

**1. Emission backpressure.** `await stream.emit(...)` and `await ctx.emit(...)` return only
when the engine has accepted the emission. When a consumer uses `timing.busy = queue` and its
queue (`timing.queue_size`) is full, the producer waits. This is FIFO with backpressure, the
default.

**2. Inside the reader.** A reader must not stall the device or the process it reads while it
waits for the engine. Readers therefore keep a bounded buffer between the device and the
stream, drop the oldest data when it is full, and count what they dropped:

| Reader | Buffer | Counter |
|---|---|---|
| Process Output / Error | 4 MB before the first reader, then 4096 chunks per reader | `dropped_chunks` |
| Serial Receive Stream | the operating system's and pyserial's input buffer | `resync_bytes` (frames skipped while looking for the header) |
| Simulated serial devices | 4096 bytes | `overruns` on the port (like a UART overflow) |
| Microphone Input | `queue_blocks` blocks (default 32) filled by the driver callback; `overflow` drops the oldest or newest | `dropped_blocks`; `overflows` for samples lost in the driver |
| Speaker Output | `buffer_seconds` of frames read by the driver callback; `when_full` waits (backpressure) or drops | `dropped_frames`; `silent_frames` when the callback found the buffer empty or busy; `underflows` |
| Camera Capture | `queue_frames` frames (default 4) filled by the grabber thread; `overflow` drops the oldest or newest | `dropped_frames`, `read_failures`; `skipped_frames` for `every` |
| Video File Read | `queue_frames` frames, lossless: the grabber waits for the workflow | none |

Driver callbacks (PortAudio) and grabber threads (OpenCV) never block on the workflow and never
emit: they copy into the bounded queue, count losses and wake the stream body on the event
loop. Audio blocks and video frames also carry their own `frame` or `index` numbers, so a
consumer sees a gap even when it was not watching the counters.

**3. In the graph.** The consumer's busy policy chooses the semantics:

* *FIFO*: `queue` (bounded, backpressure) or a FIFO Queue node with an `overflow` policy
  (`drop_oldest`, `drop_newest`, `error`).
* *Latest value*: `latest` keeps only the newest pending activation, the right choice for
  displays and plots; `drop` discards arrivals while busy. Both count `dropped`.
* *Batches*: emit blocks (chunks, frames, arrays) rather than single samples where the source
  allows it, and use Batch Collector or Rolling Buffer to group values. One activation per
  block costs far less than one per sample.

**Dropped-sample reporting.** Never drop silently. Use `ctx.count(name, n)` (or
`stream.count`) with a descriptive name (`dropped`, `dropped_chunks`, `overruns`, `missed_ticks`);
counters appear in the runtime inspector and the run result.

**Timestamps and sequence numbers.** Every emission carries metadata: a global `seq`, and
`time` (wall-clock Unix seconds in realtime unless the emitter passes `time=`). Pass the acquisition
time when the device or protocol provides one. Device-side sequence numbers belong in the
payload (the simulated telemetry frame has one), so gaps can be detected downstream.

**Threads.** Emission happens on the engine's event loop, inside the stream's `async` body.
Blocking reads go through `await stream.run_blocking(fn, ...)`; never call `emit` from a
foreign thread. A driver callback thread should hand data to the stream body through a bounded
queue. `Stream.cancel()` and `Resource.close()` are thread-safe.

**Cancellation.** Cooperative. Blocking calls use short timeouts (0.1 to 0.2 s) so a stopping
run ends promptly; a node's `cancel()` calls `stream.cancel()` or `resource.interrupt()`.

**Sources versus streaming nodes.** A source (`generate()`) runs for the whole run and needs no
input: clocks, simulated generators, a listener. A streaming node starts from an activation, so
it can wait for a handle (a process, a port, a socket) produced upstream, and restarts when it
is activated again. Both need realtime mode.

**Large values.** Values travel by reference and are never copied by the engine. Do not mutate
a value after emitting it: emit a fresh `bytes`, list or array (or a read-only view) per
emission, and let consumers copy only when they modify. NumPy results, audio blocks and video
frames are read-only arrays for this reason.

**Performance checks.** `tests/test_streaming_performance.py` runs on simulated devices and
fails when these regress: a microphone at 48 kHz with 128-frame blocks (375 blocks per second)
delivers 200 blocks without a drop; 640 x 480 camera frames at 120 fps fan out to two
consumers as the same array object (no copies, no drops); a 32 MB array goes through Reshape,
Transpose and Slice and still shares memory with the source.

**Displays never slow a run.** Display nodes call `ctx.show(...)`, which only replaces the
latest value for that node; the engine sends at most `rate` updates per second (capped by
`RunOptions.display_max_rate`) and drops the intermediate ones. A 1 kHz source drawn on a plot
costs one dictionary write per sample.

**Examples.** `workflows/example-g-historical-simulation.json` drives a replay one step at a
time: the step clock emits a tick, the replay emits the next record, and the recorder's `@done`
steps the clock again, so the simulation is completion-driven and runs as fast as the graph
finishes (validation warns about the `event_cycle`, which is intended). Set the clock to an
interval instead to pace it in accelerated or real time. `example-e-record` and
`example-e-analysis` show a recording made with a virtual clock and replayed with
`speed = 0` (as fast as possible) giving identical results on every run.
