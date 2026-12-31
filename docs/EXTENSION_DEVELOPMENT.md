# Developing QUANTA extensions

The [extension catalog](EXTENSIONS.md) lists every bundled extension as a working reference.

This is the reference for the public extension SDK (`quanta.sdk`). It covers the manifest,
registration, nodes, lifecycle, timing, contexts, errors, value ownership, typing limits and
distribution, followed by complete, working examples.

Every file in the [examples](#8-examples) and [testing](#12-testing-an-extension) sections is
extracted and run by `tests/test_documented_sdk.py`. When the SDK changes, those tests fail
until this document is updated.

Related documents: [ARCHITECTURE.md](ARCHITECTURE.md) (system design),
[TIMING.md](TIMING.md) (full execution timing specification).

## Contents

1. [What an extension is](#1-what-an-extension-is)
2. [Layout and manifest](#2-layout-and-manifest)
3. [Registration](#3-registration)
4. [Node reference](#4-node-reference)
5. [Lifecycle](#5-lifecycle)
6. [Timing](#6-timing)
7. [Contexts](#7-contexts)
8. [Examples](#8-examples)
9. [Errors](#9-errors)
10. [Values, ownership and native resources](#10-values-ownership-and-native-resources)
11. [Static typing limitations](#11-static-typing-limitations)
12. [Testing an extension](#12-testing-an-extension)
13. [Distribution](#13-distribution)
14. [SDK surface and stability](#14-sdk-surface-and-stability)
15. [Dynamic interfaces, code-executing and structural nodes](#15-dynamic-interfaces-code-executing-and-structural-nodes)

## 1. What an extension is

An extension is a directory with a `quanta.toml` manifest and an `__init__.py` that defines a
`register(api)` function. It contributes node definitions and, optionally, data types.

* Extensions import only from `quanta.sdk`. The bundled `quanta.demo` and `quanta.timing`
  extensions follow the same rule and get no special access.
* Extensions run in the QUANTA process, in the same Python environment as the core and every
  other extension. They are **not sandboxed**: an extension can do anything your user account
  can do.
* Reading a manifest never runs code. Extension code is imported only after every declared
  prerequisite is satisfied.

## 2. Layout and manifest

```
acme-examples/
  quanta.toml        manifest (required)
  __init__.py        entry module (required, even when "entry" points elsewhere)
  arithmetic.py      any other modules, imported with relative imports
  ...
```

The loader imports the directory as a package under a private module name
(`quanta_ext_<id>`), so modules inside it use relative imports (`from .arithmetic import
Divide`). Do not import another extension's modules by that private name.

### 2.1 Manifest keys

All keys live in the `[extension]` table. Unrecognized keys are ignored.

| Key | Required | Meaning |
|---|---|---|
| `id` | yes | Lowercase, dot separated (`acme.examples`). `core` and `core.*` are reserved. Prefix of every node and type id. |
| `name` | yes | Human-readable name. |
| `version` | yes | PEP 440 version of the extension (`1.0.0`). |
| `description`, `author`, `license`, `repository` | no | Metadata shown in the extension manager. |
| `quanta` | no | PEP 440 specifier of compatible core versions. Use `">=0.1,<0.2"` for the 0.1 SDK. |
| `python` | no | PEP 440 specifier of compatible Python versions. |
| `entry` | no | `"module:function"`, default `"__init__:register"`. `module` is relative to the extension directory. |
| `python_dependencies` | no | PEP 508 requirement strings. Environment markers are honored. |
| `requires` | no | Table of extension id to version specifier. Loaded first; missing ones block loading. |
| `optional_requires` | no | Same shape. Affect load order only; never installed automatically. |
| `[extension.sources]` | no | Where to fetch required extensions: a Git URL, a path relative to this extension, or `{git, ref, path, subdir}`. |
| `[[extension.system_dependencies]]` | no | Non-Python prerequisites, checked but never installed (see below). |
| `capabilities`, `resources` | no | Informational. Not enforced by the core. |

`system_dependencies` entries take `name`, `kind` (`executable` on `PATH`, `library` found by
the OS loader, `env` variable set, `file` exists, with environment variables expanded),
`check` (what to look for, defaults to `name`), `optional`, `description`, `url` and `install`
(instructions keyed by `windows`, `linux`, `macos` or `default`). Checks never execute
anything. A missing required entry leaves the extension unimported with status
`missing_dependency`, and the error shows the install instructions for the current platform.

### 2.2 Load statuses

| Status | Cause |
|---|---|
| `loaded` | `register(api)` returned and every registration was accepted. |
| `failed` | Invalid manifest, import error, exception in `register`, rejected registration, dependency cycle, or duplicate id at the same location. `error` and `traceback` hold the details. |
| `incompatible` | `quanta` or `python` specifier not satisfied. Not imported. |
| `missing_dependency` | A required extension, Python package or system prerequisite is missing. Not imported. |
| `disabled` | Disabled by the user. |
| `shadowed` | The same id exists at a location with higher precedence (linked > managed > bundled). |

A broken extension never stops QUANTA from starting, and never affects other extensions
(except those that `require` it).

## 3. Registration

The entry function receives an `ExtensionAPI`:

| Method or attribute | Purpose |
|---|---|
| `register_node(cls)` | Register a `Node` subclass. Returns the class, so it also works as a decorator. |
| `register_nodes(*classes)` | Register several classes. |
| `register_type(typedef=None, **kwargs)` | Register a `TypeDef` (or build one from keyword arguments). Returns it. |
| `register_compatibility(source, target)` | Allow outputs of type `source` to connect to inputs of type `target`, unchanged. |
| `register_preview(type_id, fn)` | Set the preview function of a type that has none (including core types). |
| `register_visualization(key, module_path)` | Reserved for custom frontend modules. Accepted, currently unused. |
| `extension_id`, `path`, `logger` | The extension id, its directory, and a `logging.Logger` named `quanta.ext.<id>`. |

Registrations are staged. They are committed only after `register` returns, in this order:
types, compatibility rules, previews, nodes. If anything fails (an exception in `register`,
an invalid node definition, an id outside the namespace, a duplicate), nothing from the
extension stays registered and its status is `failed`.

Rules checked at commit:

* Node identifiers and type ids must start with `<extension id>.`.
* Node identifiers match `^[a-z][a-z0-9_\-]*(\.[a-z][a-z0-9_\-]*)+$`.
* Every port type must already be registered (core types, your types, or types of extensions
  you `require`). Register your types in the same `register` call; they commit before nodes.
* A type's `parent` must already exist.

`register` should only declare things. Do not open files, start threads, contact servers or
install packages there; that belongs in node `setup()`.

## 4. Node reference

A node definition is a subclass of `quanta.sdk.Node`. The class describes the node; QUANTA
creates **one instance per workflow node per run**, so instance attributes never leak between
workflow nodes or between runs.

### 4.1 Class attributes

| Attribute | Default | Meaning |
|---|---|---|
| `identifier` | required | Stable id saved in workflow files. Never rename it. |
| `display_name` | last id segment | Label in the editor. |
| `description` | class docstring | Help text. |
| `category` | `"Uncategorized"` | Palette group, `/` separated (`"Acme/Math"`). |
| `version` | `"1.0.0"` | Node definition version. Workflows saved with another version get a `version_mismatch` warning. |
| `inputs` / `outputs` | `{}` | Data ports: name to `Input` / `Output`. |
| `event_inputs` / `event_outputs` | `{}` | Event ports: name to `EventInput` / `EventOutput`. |
| `parameters` | `{}` | Name to `Parameter`. On the class this is the schema; on an instance `self.parameters` holds the validated values. |
| `auto` | `None` | Automatic activation policy: `all_new`, `any_new`, `once`, `never`, or `None` (derived; see [6.2](#62-automatic-policy)). |
| `stateful` | `False` | The instance keeps state between activations. `reset()` is called after `setup()`. Cannot be combined with `concurrent_safe`. |
| `concurrent_safe` | `False` | Activations of one instance may run in parallel (`timing.busy = "parallel"`). |
| `side_effects` | `False` | The node changes the outside world. Runs with `allow_side_effects=False` refuse to start. |
| `state_boundary` | `False` | Data inputs never trigger it in the same instant, so it may close a data cycle (requires effective `auto = "never"`). |
| `time_domain` | `"realtime"` | Sources only: `"virtual"` or `"realtime"`. Decides the run mode (see [6.5](#65-run-modes)). |
| `run_in_thread` | `True` | A synchronous `process()` runs in a worker thread. Set `False` for cheap nodes and for thread-affine code. |
| `deterministic`, `cacheable` | `True`, `False` | Declared and reported in node descriptions. The engine does not act on them yet. |
| `resources` | `{}` | Free-form, reported in node descriptions. |
| `widget` | `None` | Declarative UI widget drawn on the node and the dashboard, for example `{"kind": "slider", "parameter": "value", "event": "set"}`. See [VISUALIZATION.md](VISUALIZATION.md#3-controls). |

Port names must match `^[A-Za-z_][A-Za-z0-9_]*$`. A name cannot be used for both a data and an
event port in the same direction. Names starting with `@` are reserved for the control ports
`@exec`, `@publish`, `@done` and `@error`, which every node has.

`Node.definition_errors()` returns the problems QUANTA would reject at registration (except
namespace and unknown-type checks, which need the registry). It is useful in unit tests.

### 4.2 Ports

```python
Input(type, description="", optional=False, constraints={}, display_name=None)
Output(type, description="", constraints={}, display_name=None)
EventInput(description="", display_name=None)
EventOutput(description="", display_name=None)
```

* `type` is a type id string: `core.bool`, `core.int`, `core.float`, `core.string`,
  `core.bytes`, `core.list` (list or tuple), `core.dict` (any mapping), `core.event`,
  `core.file` (`FileRef`), `core.any` (inputs only: accepts anything), or a registered
  extension type.
* A data input accepts one connection. An event input accepts any number.
* An optional input may be unconnected; `inputs` then has no key for it. Under `all_new`,
  optional inputs do not trigger activations, but their latest value is latched when another
  input triggers.
* `constraints` are matched at connection time: an input constrained with `{"ndim": 2}`
  accepts only outputs declaring an equal value (`None` or `"*"` on the input means any). A
  type's `constraint_checker` can replace that rule.
* Compatibility: same type, a subtype (`parent` chain), an explicit compatibility rule, or a
  `core.any` input. Nothing converts implicitly; `core.int` does not connect to `core.float`.

### 4.3 Parameters

```python
Parameter(type, default=None, description="", display_name=None, minimum=None, maximum=None,
          step=None, choices=None, unit=None, control=None, required=False, runtime_mutable=False)
```

| `type` | Accepted values |
|---|---|
| `float` | int or float (stored as float), finite, not bool |
| `int` | int, or a float with an integral value; not bool |
| `bool` | bool |
| `choice` | one of `choices` (required) |
| `string`, `text`, `file`, `directory` | str (`text` is multiline; `file` and `directory` are paths) |
| `secret` | str: the *name* of a secret, resolved with `ctx.secret(name)`; the value never enters the workflow file |

* `minimum`/`maximum` bound numbers. `step`, `unit` and `control` (for example `"slider"`) are
  editor hints.
* `default` is validated when the class is defined; an invalid default raises
  `ParameterError` at import and the extension fails to load.
* `None` means unset. It is allowed unless `required=True`.
* Values are validated when the workflow is validated (`invalid_parameter`) and when the
  instance is created.
* Only `runtime_mutable=True` parameters can change while a run is in progress
  (`run.set_parameter(node, name, value)`). Read `self.parameters[...]` on each activation
  instead of caching it if you want to see changes.

### 4.4 Hooks

| Hook | Sync/async | When |
|---|---|---|
| `setup(self, context)` | either | Once per run, before any activation. `context` is an `ActivationContext` with `cause == "setup"`. |
| `reset(self)` | sync only | Right after `setup()`, only when `stateful = True`. Initialize state here. |
| `process(self, inputs, context)` | either | One activation. Return a dict with some or all outputs, or `None`. |
| `generate(self, context)` | async only | Sources only. Overriding it makes the node a source. |
| `cancel(self)` | sync only | The run is cancelled while this node is running. Called from the event-loop thread. |
| `teardown(self, context)` | either | When the run closes. Receives the same context object as `setup()`. |

Sync `setup`, `reset`, `cancel` and `teardown` run on the event-loop thread and must not block
for long. Async hooks run on the loop.

## 5. Lifecycle

For each run:

1. Every node instance is created (`Node.__init__` validates parameters). Prefer `setup()` to
   overriding `__init__`; if you override it, call
   `super().__init__(parameters, instance_id=instance_id)`.
2. `setup()` runs for every enabled node in workflow order, followed for stateful nodes by
   `reset()`. If a `setup()` fails, that node is `failed` with reason `setup failed`, the
   remaining setups still run, and no activation happens: the run ends as `failed`.
3. Sources start, `once` nodes activate, and activations follow the timing rules.
4. The run ends (quiescent, cancelled, `max_activations`, or `fail_fast`). The engine waits for
   worker threads still running `process()` before reporting the result.
5. `teardown()` runs for every node whose `setup()` was called, **including nodes whose setup
   failed and runs that failed or were cancelled**. Write teardown so it tolerates a partial
   setup. Exceptions in teardown are logged and ignored.

`Engine.run()` and `run_sync()` always close the run. Host code that uses `prepare()` and
`execute()` directly must call `await run.close()` for teardown to happen.

`self.instance_id` is the workflow node id. A fresh instance is created for every run, so
state set in `setup()` or `reset()` always starts clean.

## 6. Timing

This section summarizes what an extension author needs. [TIMING.md](TIMING.md) is the full
specification.

### 6.1 Activations

An activation is one call of `process()`. `context.cause` says why it happened:

| `cause` | Trigger |
|---|---|
| `"exec"` | An event on `@exec` (a clock tick, another node's `@done`, the UI trigger button). |
| `"event"` | An event on a declared event input. `context.event.port` names the input. |
| `"data"` | New input data, under the automatic policy. |
| `"start"` | Run start, for `once` nodes. |

Inputs are latched (by reference) when the activation is created. If a required input has no
value yet, an event-triggered activation is skipped and counted as `not_ready`.

### 6.2 Automatic policy

The automatic policy applies only while `@exec` is not connected; connecting `@exec` turns it
off. It comes from the workflow instance's `timing.auto`, else the class's `auto`, else:

* `never` if the class declares event inputs,
* `all_new` if data inputs are connected (activate when every connected required input has a
  new value),
* `once` otherwise (activate once at run start).

`any_new` activates when any connected input is new and every required input has a value.

### 6.3 Publication and control ports

* The returned outputs are published in one step. Only after that are fired events delivered,
  then `@done`. A node triggered by one of those events always sees the data of the same
  activation.
* Returning a subset of outputs updates only those; `all_new` consumers of the others wait.
* When `@publish` is connected, results are held until a `@publish` event arrives.
* A failed activation publishes nothing and fires `@error` with the error message as payload.

### 6.4 Busy policies

Set per workflow instance in `timing.busy`: `queue` (default, bounded by `timing.queue_size`,
default 16, with backpressure), `drop`, `latest`, or `parallel` (up to `timing.max_parallel`;
only for `concurrent_safe` classes). Otherwise activations of one instance never overlap.
Across all nodes, at most `max_concurrency` (a run option, default 8) `process()` calls run at
once.

### 6.5 Run modes

* **deterministic**: chosen automatically when every active source has
  `time_domain = "virtual"`. Emissions are merged by `(time, workflow order, emission order)`
  and each one is processed to quiescence in delta cycles. Same workflow, same values and
  event order. Deterministic scheduling does not make random numbers or I/O reproducible;
  seed your generators.
* **realtime**: chosen when any active source is realtime. Activations commit as they finish.

A realtime source cannot run in deterministic mode (`nondeterministic_source`).

### 6.6 Sources

A source overrides `async def generate(self, context)` and calls
`await context.emit(outputs, events, time=..., tick=..., domain=...)` in a loop. Each emission
is committed like an activation: data, then events. `emit` waits for backpressure (in
deterministic mode, until all consequences are processed). When `generate()` returns, the
source fires `@done`; when it raises, it fails and fires `@error`. Sources receive no data
inputs. Long-running sources should stop when `context.cancelled` becomes true. Never block
inside `generate()`; use `await asyncio.to_thread(...)` for blocking calls.

A source that pauses until a control event arrives (pause/resume, single steps) must wait with
`await context.wait_for(asyncio_event, timeout=None)`, which returns False after `timeout`
seconds. Set the event from `process()`, which handles the source's event inputs on the same
event loop. In deterministic mode a waiting source does not hold other sources back; a bare
`await event.wait()` would (see docs/TIMING.md §5). Virtual Clock and Replay are examples.

### 6.7 Metadata

Every published value carries metadata (`seq`, `time`, `domain`, `tick`, `source`, `cause`),
readable with `context.meta(port)`. An activation inherits `time`/`domain`/`tick` from its
event, or from its inputs when they all agree. Payloads are never wrapped.

## 7. Contexts

`ActivationContext` (alias `ExecutionContext`) is passed to `setup`, `process` and `teardown`.
A new one is created per activation, so parallel activations never share one.
`SourceContext` is passed to `generate`.

Both have:

| Member | Meaning |
|---|---|
| `run_id`, `node_id` | Ids of the run and of the workflow node. |
| `settings` | The workflow's `settings` dict (read-only by convention). |
| `logger` | `logging.Logger` named `quanta.node.<node id>`. |
| `cancelled` | `True` once the run is cancelled. Poll it in long loops. |
| `secret(name)` | Resolve a secret: environment variable `QUANTA_SECRET_<NAME>`, then the local secrets file. Raises `KeyError` if unknown. |
| `count(name, n=1)` | Increment a custom counter shown in the inspector (`RunResult.nodes[id].counters`). |
| `log(message, level="info")` | Log and send a `node_log` event to observers (the UI). |
| `progress(fraction=None, message=None)` | Send a `node_progress` event. |
| `show(kind, data, *, rate=None)` | Send bounded, JSON-friendly display data (`node_display`), for example `show("text", {"text": "..."})`. `data` may be a callable, evaluated only when the message is sent. With `rate`, messages are coalesced to the latest and sent at most `rate` per second. The latest display per node is in `RunResult.displays`. Kinds and data shapes: [VISUALIZATION.md](VISUALIZATION.md). |
| `observed` | `True` while a UI or other listener receives run events. Lets expensive displays skip work in headless runs. |
| `codec` | A `ValueCodec` over the run's type registry: `encode(value, type_id=None)` gives JSON-safe data, `decode(data)` restores it (see §10.1). |

`ActivationContext` only:

| Member | Meaning |
|---|---|
| `cause` | `"exec"`, `"event"`, `"data"`, `"start"`, or `"setup"` in setup and teardown. |
| `event` | The triggering `Event` (`name`, `payload`, `time`, `seq`, `domain`, `tick`, `source`, `port`), or `None`. `name` is the port that fired (`"tick"`, `"@done"`, ...), `port` the one that received it. |
| `time`, `domain`, `tick`, `cause_seq` | Timing of the cause. |
| `meta(port)` | `Meta` of the latched value on an input, or `None`. |
| `fire(port, payload=None, *, time=None, domain=None, tick=None)` | Fire a declared event output after this activation's outputs are published. The keyword arguments override the inherited timing (for derived clocks). |

`SourceContext` only: `await emit(outputs=None, events=None, *, time=None, tick=None,
domain=None)`. `events` is a list of event output names or a dict of name to payload.
`await wait_for(asyncio_event, timeout=None)` waits for a control event without holding other
sources back in deterministic mode (§6.6).
`domain` defaults to the source's node id.

`log`, `progress`, `show` and `count` may be called from a worker thread
(`run_in_thread = True`). `fire` only records the event; delivery happens after `process()`
returns.

## 8. Examples

The examples form two complete extensions, `acme.examples` and `acme.semver`, plus a small
third one, `acme.licensed`, that demonstrates prerequisites:

| Example | Shows |
|---|---|
| [8.1 Simple arithmetic](#81-simple-arithmetic) | Ports, parameters, `NodeError`, the `once` and `all_new` policies |
| [8.2 Clock-triggered random](#82-clock-triggered-random-numbers) | `@exec`, clock ticks, seeding, `context.tick` |
| [8.3 Stateful counter](#83-stateful-counter) | `stateful`, `reset()`, runtime-mutable parameters |
| [8.4 Async](#84-async-nodes-and-sources) | async `process()`, an async source, parallel activations |
| [8.5 Custom type](#85-custom-type) | `TypeDef`, validator, metadata, preview |
| [8.6 Custom events](#86-custom-events) | `EventInput`, `EventOutput`, `context.fire`, `context.event`, `@error` |
| [8.7 Resources and ownership](#87-resources-and-ownership) | `setup`/`teardown`, `side_effects`, publishing immutable copies |
| [8.8 External package](#88-external-python-package) | `python_dependencies` |
| [8.9 System prerequisites](#89-system-prerequisites) | `system_dependencies` |

The workflows use the bundled `quanta.timing` extension for clocks.

### Manifest and entry point

<!-- file: acme-examples/quanta.toml -->
```toml
[extension]
id = "acme.examples"
name = "Acme SDK examples"
version = "1.0.0"
description = "Complete examples of the QUANTA extension SDK."
author = "Acme"
license = "MIT"
quanta = ">=0.1,<0.2"
python = ">=3.11"
```

<!-- file: acme-examples/__init__.py -->
```python
from .arithmetic import Divide, Number
from .asynchronous import Countdown, SlowSquare
from .counter import Counter
from .events import EventLog, Window
from .interval import INTERVAL, IntervalWidth, MakeInterval
from .random_tick import RandomOnTick
from .resources import CsvWriter, History


def register(api):
    api.register_type(INTERVAL)
    api.register_nodes(Number, Divide, RandomOnTick, Counter, Countdown, SlowSquare,
                       MakeInterval, IntervalWidth, Window, EventLog, History, CsvWriter)
```

### 8.1 Simple arithmetic

<!-- file: acme-examples/arithmetic.py -->
```python
from __future__ import annotations

from typing import Any, cast

from quanta.sdk import ActivationContext, Input, Node, NodeError, Output, Parameter


class Number(Node):
    """Publishes a configured number once at run start."""
    identifier = "acme.examples.number"
    display_name = "Number"
    category = "Acme/Math"
    outputs = {"value": Output("core.float")}
    parameters = {"value": Parameter("float", default=0.0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, context):
        return {"value": self.parameters["value"]}


class Divide(Node):
    """a / b, rounded to `precision` digits."""
    identifier = "acme.examples.divide"
    display_name = "Divide"
    category = "Acme/Math"
    inputs = {"a": Input("core.float", description="dividend"),
              "b": Input("core.float", description="divisor")}
    outputs = {"quotient": Output("core.float")}
    parameters = {"precision": Parameter("int", default=6, minimum=0, maximum=15)}
    run_in_thread = False

    def process(self, inputs: dict[str, Any], context: ActivationContext | None) -> dict[str, Any]:
        if inputs["b"] == 0:
            raise NodeError("division by zero")
        precision = cast(int, self.parameters["precision"])
        return {"quotient": round(inputs["a"] / inputs["b"], precision)}
```

`Number` has no inputs, so its derived policy is `once`. `Divide` has two required inputs, so
it is `all_new`: it runs when both have a value. `run_in_thread = False` because the work is
too small to be worth a thread. `Divide` carries type annotations; see
[section 11](#11-static-typing-limitations) for why `cast` is needed.

<!-- file: workflows/divide.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "7 / 2",
  "nodes": [
    {"id": "seven", "type": "acme.examples.number", "parameters": {"value": 7.0}},
    {"id": "two", "type": "acme.examples.number", "parameters": {"value": 2.0}},
    {"id": "div", "type": "acme.examples.divide"}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "seven", "port": "value"}, "target": {"node": "div", "port": "a"}},
    {"id": "c2", "source": {"node": "two", "port": "value"}, "target": {"node": "div", "port": "b"}}
  ]
}
```

Result: `div.quotient == 3.5`.

### 8.2 Clock-triggered random numbers

<!-- file: acme-examples/random_tick.py -->
```python
import random

from quanta.sdk import Node, Output, Parameter


class RandomOnTick(Node):
    """Draws a uniform random number on every @exec event (connect a clock's tick)."""
    identifier = "acme.examples.random_on_tick"
    display_name = "Random on Tick"
    category = "Acme/Random"
    outputs = {"value": Output("core.float"), "tick": Output("core.int")}
    parameters = {
        "low": Parameter("float", default=0.0),
        "high": Parameter("float", default=1.0),
        "seed": Parameter("int", default=None, description="leave empty for a new sequence each run"),
    }
    stateful = True
    deterministic = False
    run_in_thread = False

    def reset(self):
        self._rng = random.Random(self.parameters["seed"])

    def process(self, inputs, context):
        value = self._rng.uniform(self.parameters["low"], self.parameters["high"])
        return {"value": value, "tick": context.tick if context.tick is not None else -1}
```

The generator is instance state, created in `reset()`, so each run and each workflow node has
its own. Connecting `@exec` disables the automatic policy; without that connection the node
would run once at start.

<!-- file: workflows/random-on-tick.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "Five seeded random numbers",
  "nodes": [
    {"id": "clock", "type": "quanta.timing.virtual_clock", "parameters": {"count": 5, "interval": 0.5}},
    {"id": "rnd", "type": "acme.examples.random_on_tick", "parameters": {"low": 0.0, "high": 10.0, "seed": 42}}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "clock", "port": "tick"}, "target": {"node": "rnd", "port": "@exec"}}
  ]
}
```

The virtual clock makes this a deterministic run. `rnd` activates 5 times; its last outputs
are the fifth number drawn from `random.Random(42)` and `tick == 4`. Two runs give the same
values. With `quanta.timing.realtime_clock` instead, the same node runs on the wall clock.

### 8.3 Stateful counter

<!-- file: acme-examples/counter.py -->
```python
from quanta.sdk import Node, Output, Parameter


class Counter(Node):
    """Adds `step` on every activation, starting from `start`."""
    identifier = "acme.examples.counter"
    display_name = "Counter"
    category = "Acme/State"
    outputs = {"count": Output("core.int")}
    parameters = {
        "start": Parameter("int", default=0),
        "step": Parameter("int", default=1, runtime_mutable=True),
    }
    stateful = True
    run_in_thread = False

    def reset(self):
        self.value = self.parameters["start"]

    def process(self, inputs, context):
        self.value += self.parameters["step"]
        return {"count": self.value}
```

* `stateful = True` makes the engine call `reset()` after `setup()`, and forbids
  `busy = "parallel"`.
* `step` is read on every activation, so `run.set_parameter("count", "step", 5)` takes effect
  from the next activation. `start` is not runtime-mutable: `set_parameter` raises
  `ParameterError`.

<!-- file: workflows/counter.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "Count four ticks by two",
  "nodes": [
    {"id": "clock", "type": "quanta.timing.virtual_clock", "parameters": {"count": 4}},
    {"id": "count", "type": "acme.examples.counter", "parameters": {"start": 0, "step": 2}}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "clock", "port": "tick"}, "target": {"node": "count", "port": "@exec"}}
  ]
}
```

Result: `count.count == 8`. Running again gives 8 again: every run gets a fresh instance.

### 8.4 Async nodes and sources

<!-- file: acme-examples/asynchronous.py -->
```python
import asyncio

from quanta.sdk import EventOutput, Input, Node, Output, Parameter


class Countdown(Node):
    """Emits start, start-1, ..., 1, one virtual second apart, then finishes."""
    identifier = "acme.examples.countdown"
    display_name = "Countdown"
    category = "Acme/Sources"
    outputs = {"remaining": Output("core.int")}
    event_outputs = {"step": EventOutput("one event per number")}
    parameters = {"start": Parameter("int", default=3, minimum=1)}
    time_domain = "virtual"

    async def generate(self, context):
        for i, n in enumerate(range(self.parameters["start"], 0, -1)):
            if context.cancelled:
                return
            await context.emit({"remaining": n}, ["step"], time=float(i), tick=i)


class SlowSquare(Node):
    """Squares its input after an asynchronous wait (a stand-in for network or disk I/O)."""
    identifier = "acme.examples.slow_square"
    display_name = "Slow Square"
    category = "Acme/Async"
    inputs = {"x": Input("core.int")}
    outputs = {"y": Output("core.int")}
    parameters = {"delay": Parameter("float", default=0.01, minimum=0.0, unit="s")}
    concurrent_safe = True

    async def setup(self, context):
        context.log("ready")

    async def process(self, inputs, context):
        await asyncio.sleep(self.parameters["delay"])
        context.count("squared")
        return {"y": inputs["x"] ** 2}
```

* `Countdown` is a source because it overrides `generate()`. It is `virtual`, so a workflow
  whose only source is a countdown runs in deterministic mode. Its `@done` fires after the last
  number.
* An async `process()` runs on the event loop and is cancelled at its next `await`;
  `run_in_thread` does not apply to it. It must never block: use `await asyncio.to_thread(...)`
  for blocking libraries.
* `SlowSquare` keeps no per-activation state on `self`, so it is `concurrent_safe`.

<!-- file: workflows/countdown.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "Square a countdown",
  "nodes": [
    {"id": "down", "type": "acme.examples.countdown", "parameters": {"start": 3}},
    {"id": "sq", "type": "acme.examples.slow_square", "parameters": {"delay": 0.001}}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "down", "port": "remaining"}, "target": {"node": "sq", "port": "x"}}
  ]
}
```

Result: `sq` runs 3 times, `sq.y == 1`, and its `squared` counter is 3.

Parallel activations need a realtime source and the `parallel` busy policy on the instance:

<!-- file: workflows/parallel.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "Overlapping slow squares",
  "nodes": [
    {"id": "clock", "type": "quanta.timing.realtime_clock",
     "parameters": {"rate": 100.0, "count": 4, "missed": "catch_up"}},
    {"id": "sq", "type": "acme.examples.slow_square", "parameters": {"delay": 0.05},
     "timing": {"busy": "parallel", "max_parallel": 4}}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "clock", "port": "index"}, "target": {"node": "sq", "port": "x"}}
  ]
}
```

The realtime clock makes this a realtime run. Up to four squares overlap, and all four
complete. With the default `queue` policy they would run one after another.

### 8.5 Custom type

<!-- file: acme-examples/interval.py -->
```python
from dataclasses import dataclass

from quanta.sdk import Input, Node, NodeError, Output, Parameter, TypeDef


@dataclass(frozen=True)
class Interval:
    low: float
    high: float

    @property
    def width(self) -> float:
        return self.high - self.low


INTERVAL = TypeDef(
    id="acme.examples.interval",
    display_name="Interval",
    color="#7e57c2",
    description="A closed range [low, high].",
    validator=lambda v: isinstance(v, Interval) and v.low <= v.high,
    metadata=lambda v: {"width": v.width},
    preview=lambda v: {"kind": "text", "text": f"[{v.low:g}, {v.high:g}]"},
    serialize=lambda v: {"low": v.low, "high": v.high},
    deserialize=lambda d: Interval(float(d["low"]), float(d["high"])),
)


class MakeInterval(Node):
    """Builds an interval from two parameters."""
    identifier = "acme.examples.make_interval"
    display_name = "Make Interval"
    category = "Acme/Intervals"
    outputs = {"interval": Output("acme.examples.interval")}
    parameters = {"low": Parameter("float", default=0.0), "high": Parameter("float", default=1.0)}
    run_in_thread = False

    def process(self, inputs, context):
        low, high = self.parameters["low"], self.parameters["high"]
        if low > high:
            raise NodeError(f"low ({low}) is greater than high ({high})")
        return {"interval": Interval(low, high)}


class IntervalWidth(Node):
    """high - low."""
    identifier = "acme.examples.interval_width"
    display_name = "Interval Width"
    category = "Acme/Intervals"
    inputs = {"interval": Input("acme.examples.interval")}
    outputs = {"width": Output("core.float")}
    run_in_thread = False

    def process(self, inputs, context):
        return {"width": inputs["interval"].width}
```

`TypeDef` fields:

| Field | Called | Purpose |
|---|---|---|
| `id`, `display_name`, `color`, `description` | | Identity and port color. `id` must start with your extension id. |
| `parent` | at connection check | Subtyping: an output of this type connects to inputs of the parent type. |
| `validator(value) -> bool` | on every published output while runtime validation is on (the default) | Reject wrong values. Inherited from the nearest ancestor that has one. Keep it O(1). |
| `constraint_checker(out_constraints, in_constraints) -> str or None` | at connection check | Custom constraint matching; return a reason to refuse. |
| `metadata(value) -> dict` | on every activation while inspection is on (the default) | Extra inspector fields. The engine already reads `shape`, `dtype` and `device` attributes. Exceptions are caught. |
| `preview(value) -> dict` | on every activation while inspection is on | Bounded preview such as `{"kind": "text", "text": ...}`. Without one, a truncated `repr()` is shown. Exceptions are caught. |
| `serialize`, `deserialize` | `ValueCodec` (recordings, `context.codec`) | Turn a value into JSON-friendly data and back; see §10.1. `serializable` is reported to the UI. |

`api.register_compatibility("acme.examples.interval", "other.ext.range")` lets an interval
flow unchanged into another extension's input type when the values really are compatible.
Both types must be registered by the time the rule commits.

The value class lives in your extension's private module, so other extensions cannot import
it reliably. Expose behavior through your own nodes, or document the attributes that
consumers with `core.any` inputs may rely on.

<!-- file: workflows/interval.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "Width of [2, 5.5]",
  "nodes": [
    {"id": "make", "type": "acme.examples.make_interval", "parameters": {"low": 2.0, "high": 5.5}},
    {"id": "width", "type": "acme.examples.interval_width"}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "make", "port": "interval"}, "target": {"node": "width", "port": "interval"}}
  ]
}
```

Result: `width.width == 3.5`. The inspector shows `make.interval` as `[2, 5.5]` with
`width: 3.5`.

### 8.6 Custom events

<!-- file: acme-examples/events.py -->
```python
from quanta.sdk import EventInput, EventOutput, Input, Node, Output, Parameter


class Window(Node):
    """Fires `entered` / `left` when the value crosses into or out of [low, high]."""
    identifier = "acme.examples.window"
    display_name = "Window"
    category = "Acme/Events"
    inputs = {"value": Input("core.float")}
    outputs = {"inside": Output("core.bool")}
    event_outputs = {"entered": EventOutput("value moved inside"), "left": EventOutput("value moved outside")}
    parameters = {"low": Parameter("float", default=0.0), "high": Parameter("float", default=1.0)}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._inside = False

    def process(self, inputs, context):
        x = inputs["value"]
        inside = self.parameters["low"] <= x <= self.parameters["high"]
        if inside and not self._inside:
            context.fire("entered", x)
        elif self._inside and not inside:
            context.fire("left", x)
        self._inside = inside
        return {"inside": inside}


class EventLog(Node):
    """Records every event it receives, from any number of connections."""
    identifier = "acme.examples.event_log"
    display_name = "Event Log"
    category = "Acme/Events"
    event_inputs = {"record": EventInput("any event")}
    outputs = {"entries": Output("core.list")}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._entries = []

    def process(self, inputs, context):
        ev = context.event
        self._entries.append({"event": ev.name, "payload": ev.payload, "tick": ev.tick, "from": ev.source})
        return {"entries": list(self._entries)}
```

* `context.fire(...)` only records the event; it is delivered after `inside` is published.
  Firing an undeclared event output fails the activation.
* `EventLog` declares an event input, so its derived policy is `never`: it runs only on events.
  `context.event.name` is the port that fired, `context.event.port` the input that received it.
* `EventLog` publishes a copy of its list, never the list it keeps appending to (see
  [section 10](#10-values-ownership-and-native-resources)).

<!-- file: workflows/window.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "Window crossings",
  "nodes": [
    {"id": "clock", "type": "quanta.timing.virtual_clock", "parameters": {"count": 6, "interval": 1.0}},
    {"id": "win", "type": "acme.examples.window", "parameters": {"low": 1.5, "high": 3.5}},
    {"id": "log", "type": "acme.examples.event_log"}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "clock", "port": "time"}, "target": {"node": "win", "port": "value"}},
    {"id": "c2", "source": {"node": "win", "port": "entered"}, "target": {"node": "log", "port": "record"}},
    {"id": "c3", "source": {"node": "win", "port": "left"}, "target": {"node": "log", "port": "record"}}
  ]
}
```

Result: `log.entries` is
`[{"event": "entered", "payload": 2.0, "tick": 2, "from": "win"}, {"event": "left", "payload": 4.0, "tick": 4, "from": "win"}]`.
The events keep the tick of the clock emission that caused them.

`@error` is an event like any other. This workflow records a failure:

<!-- file: workflows/divide-by-zero.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "Record a failure",
  "nodes": [
    {"id": "one", "type": "acme.examples.number", "parameters": {"value": 1.0}},
    {"id": "zero", "type": "acme.examples.number", "parameters": {"value": 0.0}},
    {"id": "div", "type": "acme.examples.divide"},
    {"id": "log", "type": "acme.examples.event_log"}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "one", "port": "value"}, "target": {"node": "div", "port": "a"}},
    {"id": "c2", "source": {"node": "zero", "port": "value"}, "target": {"node": "div", "port": "b"}},
    {"id": "c3", "source": {"node": "div", "port": "@error"}, "target": {"node": "log", "port": "record"}}
  ]
}
```

Result: the run status is `failed`, `div` is `failed` with error `division by zero`, and
`log.entries == [{"event": "@error", "payload": "division by zero", "tick": None, "from": "div"}]`.

### 8.7 Resources and ownership

<!-- file: acme-examples/resources.py -->
```python
from collections import deque

from quanta.sdk import Input, Node, Output, Parameter


class History(Node):
    """Publishes the last `size` values as an immutable tuple."""
    identifier = "acme.examples.history"
    display_name = "History"
    category = "Acme/State"
    inputs = {"value": Input("core.float")}
    outputs = {"values": Output("core.list")}
    parameters = {"size": Parameter("int", default=3, minimum=1)}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._buffer = deque(maxlen=self.parameters["size"])

    def process(self, inputs, context):
        self._buffer.append(inputs["value"])
        return {"values": tuple(self._buffer)}


class CsvWriter(Node):
    """Writes a `tick,value` row per activation. The file stays open for the whole run."""
    identifier = "acme.examples.csv_writer"
    display_name = "CSV Writer"
    category = "Acme/Output"
    inputs = {"value": Input("core.any")}
    parameters = {"path": Parameter("file", required=True, description="file to create")}
    side_effects = True

    def setup(self, context):
        self._file = None
        self._file = open(self.parameters["path"], "w", encoding="utf-8", newline="")
        self._file.write("tick,value\n")

    def process(self, inputs, context):
        if context.cancelled:
            return None
        self._file.write(f"{context.tick},{inputs['value']}\n")
        context.count("rows")
        return None

    def teardown(self, context):
        if self._file is not None:
            self._file.close()
            self._file = None
```

* `History` owns its `deque` and publishes a new tuple each time. A consumer that latched an
  earlier tuple keeps the values it received.
* `CsvWriter` owns an OS file handle: acquired in `setup()`, released in `teardown()`, which
  also runs when the run fails or is cancelled. `self._file = None` comes first so teardown
  works even when `open()` fails.
* `side_effects = True`: a run started with `allow_side_effects=False` refuses this workflow.
* Its sync `process()` runs in a worker thread (the default). The default `queue` policy
  allows one activation at a time, so the handle is never used concurrently.

<!-- file: workflows/history.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "History and CSV",
  "nodes": [
    {"id": "clock", "type": "quanta.timing.virtual_clock", "parameters": {"count": 5}},
    {"id": "hist", "type": "acme.examples.history", "parameters": {"size": 3}},
    {"id": "csv", "type": "acme.examples.csv_writer", "parameters": {"path": "history.csv"}}
  ],
  "connections": [
    {"id": "c1", "source": {"node": "clock", "port": "time"}, "target": {"node": "hist", "port": "value"}},
    {"id": "c2", "source": {"node": "clock", "port": "time"}, "target": {"node": "csv", "port": "value"}}
  ]
}
```

Result: `hist.values == (2.0, 3.0, 4.0)`, and the CSV file has a header and 5 rows (`0,0.0`
to `4,4.0`). A relative `path` is resolved against the working directory of the QUANTA
process.

### 8.8 External Python package

A separate extension that needs a package from PyPI. It uses `packaging` so the example runs
anywhere QUANTA does; the pattern is identical for `numpy`, `torch` or any other package.

<!-- file: acme-semver/quanta.toml -->
```toml
[extension]
id = "acme.semver"
name = "Acme version tools"
version = "1.0.0"
description = "Parses and compares version strings."
quanta = ">=0.1,<0.2"
python = ">=3.11"
python_dependencies = ["packaging>=23"]
```

<!-- file: acme-semver/__init__.py -->
```python
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from quanta.sdk import Node, NodeError, Output, Parameter


class CheckVersion(Node):
    """Parses a version and tests it against a specifier such as '>=1.2,<2'."""
    identifier = "acme.semver.check"
    display_name = "Check Version"
    category = "Acme/Versions"
    outputs = {"major": Output("core.int"), "prerelease": Output("core.bool"), "matches": Output("core.bool")}
    parameters = {
        "version": Parameter("string", default="1.0.0"),
        "specifier": Parameter("string", default="", description="empty matches everything"),
    }
    run_in_thread = False

    def process(self, inputs, context):
        try:
            version = Version(self.parameters["version"])
            spec = SpecifierSet(self.parameters["specifier"])
        except (InvalidVersion, InvalidSpecifier) as exc:
            raise NodeError(str(exc)) from None
        return {"major": version.major, "prerelease": version.is_prerelease,
                "matches": spec.contains(version, prereleases=True)}


def register(api):
    api.register_node(CheckVersion)
```

<!-- file: workflows/semver.json -->
```json
{
  "format": "quanta.workflow",
  "schema_version": 1,
  "name": "Is 2.1.0rc1 in >=2,<3?",
  "nodes": [
    {"id": "check", "type": "acme.semver.check", "parameters": {"version": "2.1.0rc1", "specifier": ">=2,<3"}}
  ]
}
```

Result: `major == 2`, `prerelease is True`, `matches is True`.

How Python dependencies behave:

* The loader checks every applicable requirement before importing the extension. A missing
  or too-old package gives `missing_dependency`, naming the requirement and the installed
  version. Your module is never imported in that case, so top-level imports are safe.
* Markers select platforms: `"pywin32>=306; sys_platform == 'win32'"` is ignored elsewhere.
* The extension manager resolves your requirements together with the core's and every loaded
  extension's, so a version conflict blocks the install instead of breaking another
  extension. Use lower bounds and compatible upper bounds (`numpy>=1.26,<3`), not exact pins.
* The installer uses prebuilt wheels only and never builds packages from source. A dependency
  that has no wheel for the platform must be installed manually into QUANTA's environment
  before planning the install again.
* All extensions share one environment and one import of each package. Upgrading a package
  that is already imported needs a restart.

### 8.9 System prerequisites

<!-- file: acme-licensed/quanta.toml -->
```toml
[extension]
id = "acme.licensed"
name = "Acme licensed tools"
version = "1.0.0"
quanta = ">=0.1,<0.2"

[[extension.system_dependencies]]
name = "Acme license server"
kind = "env"
check = "ACME_LICENSE_SERVER"
description = "Address of the license server."
install = { default = "Set ACME_LICENSE_SERVER to the host:port of your license server, then restart QUANTA." }

[[extension.system_dependencies]]
name = "ffmpeg"
kind = "executable"
optional = true
description = "Only needed for video export."
url = "https://ffmpeg.org/download.html"
install = { windows = "winget install Gyan.FFmpeg", linux = "sudo apt install ffmpeg", macos = "brew install ffmpeg" }
```

<!-- file: acme-licensed/__init__.py -->
```python
import os

from quanta.sdk import Node, Output


class LicenseServer(Node):
    """Publishes the configured license server address."""
    identifier = "acme.licensed.server"
    display_name = "License Server"
    category = "Acme/Licensed"
    outputs = {"address": Output("core.string")}
    run_in_thread = False

    def process(self, inputs, context):
        return {"address": os.environ["ACME_LICENSE_SERVER"]}


def register(api):
    api.register_node(LicenseServer)
```

Without `ACME_LICENSE_SERVER`, the extension is `missing_dependency` and the error includes
the install text. The optional `ffmpeg` entry is reported by the extension manager but never
blocks loading.

## 9. Errors

### 9.1 In a node

* Raise `NodeError("message")` for failures the user should read (bad input, unreachable
  service). Any other exception is handled the same way; `NodeError` says the message is meant
  for users, so prefer it and leave raw tracebacks to bugs.
* A failed activation: the node state becomes `failed`, `error` holds `str(exception)`,
  `traceback` the full traceback, `@error` fires with the message as payload, and nothing is
  published.
* Independent branches keep running. Nodes that never ran because an upstream node failed
  end as `cancelled` with the reason. The run status is `failed`. With `fail_fast=True` the
  run stops at the first failure.
* The engine turns these mistakes into activation failures:
  * returning something other than a dict or `None`;
  * returning an undeclared output;
  * returning a value the port type's validator rejects (for example an `int` on a
    `core.float` output: return `float(x)`);
  * firing an undeclared event output.
* A failing `setup()` fails the run before any activation (see [section 5](#5-lifecycle)).
  A failing `generate()` fails the source and fires its `@error`.
* In async code, do not swallow `asyncio.CancelledError`.

### 9.2 At load and validation time

* Invalid manifest, import error, exception in `register`, or rejected registration: the
  extension is `failed`, with `error` and `traceback` shown in the extension manager and by
  `quanta extensions`. Nothing from it stays registered.
* Invalid parameter defaults, or a `choice` parameter without `choices`, raise
  `ParameterError` when the class body runs, which fails the import.
* Invalid parameter values in a workflow are reported as `invalid_parameter` during
  validation, and the run does not start.

## 10. Values, ownership and native resources

QUANTA passes values between nodes as **plain Python objects, by reference**. They are never
copied, serialized or wrapped, which is why NumPy arrays, GPU tensors and handles to native
libraries flow through a workflow at no cost. The price is a set of ownership conventions that
extensions must follow.

**Published values are shared and read-only.**
* The object you return is the object every consumer receives, possibly in several threads at
  once. Consumers must not mutate their inputs; copy first if you need to change them.
* After publishing, the producer must not mutate the object either. Return a new object on
  each activation (as `History` and `EventLog` do), or an immutable one. Reusing one output
  buffer silently changes values that downstream activations have already latched.
* Read-only is not enforced. Where the library supports it, mark data read-only
  (for example `array.flags.writeable = False`).

**Lifetimes.** An output slot holds its latest value until the next publication replaces it
or the run ends. Queued activations hold their input snapshots until they finish. Retained
outputs (sink nodes by default) stay in `RunResult.outputs` for as long as the host keeps the
result. Large or device-resident values are freed when the last of these references goes
away, and not before.

**Instance resources.** Acquire handles, sessions, devices and native contexts in `setup()`
and release them in `teardown()`. Do not acquire them at import time or in `register()`:
those run once per process, not per run, and have no matching cleanup.

**Threads.**
* With `run_in_thread = True`, a sync `process()` runs in a worker thread from the event
  loop's default executor. Successive activations may run on different threads, and on a
  different thread than `setup()` and `teardown()`, which run on the event-loop thread.
* Thread-affine native objects (some GUI toolkits, `sqlite3` connections, some device
  contexts) need `run_in_thread = False` (then `process()` must be fast, since it blocks the
  loop), an async `process()` that uses its own dedicated executor, or creation and use
  inside a single `process()` call.
* Native code that releases the GIL benefits from threads; pure-Python CPU work does not.
* A thread cannot be killed. Cancellation calls `cancel()` from the loop thread and waits for
  the thread to return, so long native calls should work in chunks and check
  `context.cancelled`. `cancel()` itself must be thread-safe (set a flag, or signal the
  library).

**Inspection cost.** With inspection on (the default), each activation records metadata and a
preview for every input and output, and validates every output. Validators, `metadata` and
`preview` therefore run on hot paths: keep them O(1), never copy data to the host or
synchronize a device in them, and give objects with an expensive `repr()` a `preview`.

### 10.1 Serialization

Values never cross a process boundary on their own, but recordings (`quanta.recording`) and
other persistence need them as data. `quanta.sdk.ValueCodec` (also `context.codec`, bound to
the run's types) does this safely, through the type registry only:

* JSON-native values (None, bool, int, str, finite floats, lists, dictionaries with string
  keys) are stored as they are; NumPy scalars become plain numbers; tuples become lists.
* Non-finite floats, bytes and dictionaries with non-string keys (or keys starting with `$`)
  are tagged (`{"$f": "nan"}`, `{"$bytes": base64}`, `{"$map": [[k, v], ...]}`).
* A value of a registered type with `serialize` becomes `{"$type": id, "value": data}`. The
  declared port type is tried first, then the most specific type whose validator accepts the
  value. Plain lists and dictionaries are never matched against types.
* `decode` only calls registered `deserialize` functions. Nothing is imported or unpickled
  from the data; unknown tags and unknown types raise `CodecError`, as do live resources and
  values without a serializer. Nesting deeper than 64 levels is refused.

Conventions for `serialize`:

* Return JSON-friendly data. It may contain other serializable values (an array inside a
  dictionary, for example): the codec encodes them recursively, so a composite type does not
  re-implement its parts. The built-in `core.event` and `core.file`, `quanta.numpy.array`
  (dtype, shape, little-endian bytes above 64 elements), `quanta.audio.block` and
  `quanta.video.frame` are examples.
* `deserialize` receives decoded data, so nested values are already objects again. Validate
  it: it may come from an untrusted file. Rebuild through the same constructor the nodes use,
  so invariants (read-only arrays, shapes) hold.
* Do not register `serialize` for handles or other live state (`Resource` subclasses are
  refused anyway). A recorder counts such values as unserializable and skips them.

**Reloading.** Disabling an extension removes its registrations, but its Python modules stay
imported. Re-enabling imports them fresh, so value classes from before are different classes.
Compiled extension modules cannot be unloaded at all. Changing code or packages that are
already imported needs a restart.

## 11. Static typing limitations

The SDK is declarative and checked at registration and at run time, not by static type
checkers. mypy or pyright cannot verify:

* **Port and type names.** Ports are declared with string type ids (`"core.float"`), and
  connections are checked by QUANTA when a workflow is validated.
* **Inputs and outputs.** `inputs` is `dict[str, Any]`, and the returned dict is not checked
  against `outputs` statically. Runtime validation (on by default; `validate_values=False`
  turns it off per run) checks returned values with the type's validator, which only looks at
  the top level: `core.list` does not check its elements.
* **`self.parameters`.** It is declared as `ClassVar[dict[str, Parameter]]` (the schema), but
  on an instance it holds the validated values. A checker infers `Parameter` for
  `self.parameters["precision"]`. Use `typing.cast` as `Divide` does, or convert explicitly
  (`int(...)`).
* **Contexts.** The base hooks do not annotate `context`. Annotate it yourself with
  `ActivationContext` (or its alias `ExecutionContext`) or `SourceContext`.
* **Custom types.** A `TypeDef` validator is a runtime check. Nothing links a type id to a
  Python class for the checker.

Tests that run your workflows (next section) are the reliable substitute.

## 12. Testing an extension

Two levels work well: call `process()` directly for pure nodes, and run small workflows for
anything that uses timing, events or the context. Contexts are created by the engine and their
constructors are not part of the public SDK, so pass `None` only to nodes that ignore the
context. `quanta.app.Quanta` and `quanta.graph` are host APIs, usable from tests.

<!-- file: acme-examples/tests/test_acme_examples.py -->
```python
from pathlib import Path

import pytest

from quanta.app import Quanta
from quanta.graph.model import Workflow
from quanta.sdk import ParameterError

EXTENSION = Path(__file__).resolve().parents[1]


def load(tmp_path):
    app = Quanta([EXTENSION], data_dir=tmp_path / ".quanta")
    app.load_extensions()
    record = app.extensions.records["acme.examples"]
    assert record.status == "loaded", record.traceback or record.error
    return app


def test_divide_workflow(tmp_path):
    app = load(tmp_path)
    workflow = Workflow.model_validate({
        "nodes": [
            {"id": "a", "type": "acme.examples.number", "parameters": {"value": 1.0}},
            {"id": "b", "type": "acme.examples.number", "parameters": {"value": 4.0}},
            {"id": "div", "type": "acme.examples.divide"},
        ],
        "connections": [
            {"source": {"node": "a", "port": "value"}, "target": {"node": "div", "port": "a"}},
            {"source": {"node": "b", "port": "value"}, "target": {"node": "div", "port": "b"}},
        ],
    })
    result = app.run_sync(workflow)
    assert result.status == "completed"
    assert result.output("div", "quotient") == 0.25


def test_divide_process_directly(tmp_path):
    Divide = load(tmp_path).nodes.get("acme.examples.divide")
    assert Divide.definition_errors() == []
    assert Divide({"precision": 2}).process({"a": 1.0, "b": 3.0}, None) == {"quotient": 0.33}
    with pytest.raises(ParameterError):
        Divide({"precision": 99})
```

Getting the class from `app.nodes` avoids importing the extension's private package by hand.

To try an extension from the command line, point QUANTA at it together with the bundled
extensions (`-e` replaces the default search path):

```
quanta -e ./extensions -e ../acme-examples nodes
quanta -e ./extensions -e ../acme-examples run ../acme-examples/workflows/divide.json
```

## 13. Distribution

An extension is distributed as its directory: a Git repository (its root, or a subdirectory
for repositories that hold several extensions) or a local folder. QUANTA does not discover
extensions through wheels or Python entry points.

Installing, from the browser's extension manager or the command line:

```
quanta ext plan https://github.com/acme/acme-examples.git --ref v1.0.0
quanta ext install https://github.com/acme/acme-examples.git --ref v1.0.0
quanta ext install ../acme-examples --editable
quanta ext lock
```

* `plan` fetches the source into a staging area, reads manifests without running code,
  resolves `requires` (through `sources` hints where needed), classifies Python requirements,
  dry-runs the package resolution against everything already installed, and checks system
  prerequisites. Nothing is imported or installed until the plan is approved.
* `install` re-checks the plan, installs packages, copies the extension into the managed
  directory, records it in `extensions.lock.json` (with the resolved Git commit) and loads it,
  or asks for a restart when it replaces code or packages that are already imported.
* `--editable` links a local directory and loads it in place, the usual setup while
  developing. Links take precedence over managed and bundled copies.
* Git sources use standard transports only (`https://`, `ssh://`, `git@host:path`). Hooks are
  disabled and Git never prompts.
* Python packages are installed from prebuilt wheels only; see
  [8.8](#88-external-python-package).
* `enable`, `disable` (with `--cascade` for dependents) and `uninstall` manage installed
  extensions. Packages are never removed implicitly.

Before publishing:

* Choose ids carefully. Extension, node and type ids are saved in workflows forever; renaming
  one turns saved nodes into `missing_definition` placeholders.
* Bump the extension `version` (PEP 440) on every release. Bump a node's `version` when its
  ports, parameters or behavior change, so old workflows show `version_mismatch`. Prefer adding
  new nodes or optional ports to changing existing ones.
* Declare `quanta = ">=0.1,<0.2"` while the SDK is pre-1.0, and `python` when you need a
  minimum version.
* Declare every Python package in `python_dependencies` and every non-Python prerequisite in
  `system_dependencies`, with install instructions. Never install anything from your code.
* Declare required extensions in `requires`, plus `sources` for those that are not available
  where QUANTA can find them.
* Ship a README, a license, and example workflows in a `workflows/` folder.
* Tag releases so users can install a fixed `--ref`.

Workflows record the extensions they use in `requirements.extensions`. When a workflow opens
without your extension, its nodes are kept as placeholders and validation names your
extension as the likely provider.

## 14. SDK surface and stability

Import only these names from `quanta.sdk`:

| Name | Kind |
|---|---|
| `Node`, `NodeError` | node base class, user-facing error |
| `Input`, `Output`, `EventInput`, `EventOutput` | port declarations |
| `Parameter`, `ParameterError` | parameter declaration and its validation error |
| `TypeDef` | type definition |
| `TypeVar` | generic port type variable (`$T` port types), see section 16 |
| `Event`, `Meta`, `FileRef` | event value, value metadata, file reference (the `core.file` value) |
| `ExtensionAPI` | the object passed to `register(api)` |
| `ActivationContext`, `ExecutionContext`, `SourceContext` | hook contexts (`ExecutionContext` is an alias of `ActivationContext`) |
| `PortSpec`, `InterfaceError`, `parse_interface` | per-instance (dynamic) interfaces, see section 15 |
| `Resource`, `ResourceClosed`, `ResourceBusy`, `resource_type` | live handles and their types, see section 17 |
| `Stream`, `StreamContext` | background streams of `streaming` nodes, see section 17 |
| `ValueCodec`, `CodecError` | safe JSON encoding of values through registered serializers, see section 10.1 |

Related host-side additions: `RunResult.displays` (latest `{kind, data}` per node) and
`RunOptions.display_max_rate` (default 60). They are part of the engine API used by the CLI and
tests, not of `quanta.sdk`.

Everything else (`quanta.engine`, `quanta.registry`, `quanta.extensions.*`, `quanta.app`, the
`staged_*` attributes of `ExtensionAPI`, private context attributes) is internal and may
change. The SDK itself may still change before a stable release; changes are listed in the
changelog.

## 15. Dynamic interfaces, code-executing and structural nodes

### 15.1 Per-instance ports

A node class can let each instance define its own ports. Set `dynamic_interface` to the
categories an instance may redefine:

```python
class Formula(Node):
    identifier = "acme.formula"
    dynamic_interface = {"inputs": True, "outputs": True}  # also "event_inputs", "event_outputs"
    inputs = {"x": Input("core.float")}    # the default interface
    outputs = {"y": Output("core.float")}
```

For each dynamic category the class-declared ports are only the default. An instance stores
its ports in the workflow as `interface`, a list of `PortSpec` records:

* `id`: stable id (letters, digits, `_`, `-`; at most 64 characters). A rename keeps the id.
* `name`: port name used by connections and by the inputs and outputs dicts. Must be an
  identifier.
* `kind`: `data` or `event`.
* `direction`: `in` or `out`.
* `type`: registered type id (data ports only; default `core.any`).
* `optional`: data inputs only.
* `constraints`, `description`, `display_name`: as for `Input` and `Output`.

An instance holds at most 64 ports, and one name cannot be both a data and an event port on
the same side. Instances without `interface` use the default ports, so existing workflows
keep loading unchanged.

The engine calls `Node.specialize(ports)` to get a cached subclass whose dynamic categories
hold the instance ports; `process` sees the usual `inputs` dict and returns outputs by name.
`default_interface(cls)` returns the default ports as records. Override the class method
`template(ports)` to return parameter values that match an interface, for example starter
code; `has_template()` reports whether a class overrides it, and the editor then shows a
**Generate template** button.

Interfaces are edited only while no run is active, through `POST /api/interface` with the
workflow, the node id, the new port list, `on_conflict` and, for a node inside a subgraph
definition, `container` (the definition id). Renames keep their connections because they
keep the port id. Removals and type changes that break connections are conflicts: with
`on_conflict: "reject"` (default) they are returned and nothing changes; with
`"disconnect"` the affected connections are removed. The server and headless code share one
implementation, so the rules are the same without the editor.

### 15.2 Nodes that run user code

Set `executes_code = True` on a node class whose parameters contain code it will execute.
Before a run starts, every such instance must be trusted: the fingerprint is a SHA-256 of
the node type, its parameters and its interface, stored in `.quanta/trust.json`. Any edit
requires trusting the code again. The editor shows a dialog; `quanta run --trust` trusts
from the CLI; an untrusted workflow makes `POST /api/runs` answer 403 and `quanta run` exit
with code 3. Trust is consent, not isolation: the code runs in the QUANTA process with your
permissions.

Use `Parameter(..., control="code", language="python")` for a code parameter; the editor
shows a code editor for it.

### 15.3 Structural nodes

`structural = True` marks subgraph structure (`core.subgraph`, `core.group_input`,
`core.group_output`). These are defined by the core, flattened away before compilation and
never executed. Extensions must not set it.

## 16. Generic ports, aliases and JSON parameters

### 16.1 Type variables

A node that works on values of any one type (a list item, a buffered value, a selected branch)
declares a type variable instead of falling back to `core.any`:

```python
from quanta.sdk import Input, Node, Output, Parameter, TypeVar

class First(Node):
    """The first item of a list."""
    identifier = "acme.first"
    type_vars = {"T": TypeVar(bound="core.any", parameter="item_type",
                              description="type of the list items")}
    inputs = {"list": Input("core.list")}
    outputs = {"item": Output("$T")}
    parameters = {"item_type": Parameter("type", default="")}

    def process(self, inputs, ctx):
        return {"item": inputs["list"][0]}
```

* A port type `"$T"` refers to `type_vars["T"]`. Several ports may share one variable.
* `TypeVar(bound, parameter=, description=)`: `bound` (default `core.any`) is the widest
  type the variable may take; `parameter` names an optional `type` parameter that pins it;
  `description` is shown in the editor.
* `describe()` lists the variables under `type_vars` (name, bound, parameter, description).

### 16.2 Binding rules

Validation binds every variable separately for each node instance, in this order:

* A `type` parameter that is set to a registered type wins. An empty value or `"auto"` means
  infer.
* Forward: the types of the outputs connected to the `$T` inputs are joined to their nearest
  common ancestor (`core.int` and `core.float` give `core.number`).
* Backward: when no input decides, the types of the inputs that the `$T` outputs feed decide;
  the most specific one is used.
* Two passes: the first uses only concrete evidence; the second keeps those results and lets
  variables that are still unbound learn from their neighbours' bounds. Chains and feedback
  loops of generic nodes therefore keep the concrete type instead of widening.
* A variable with no evidence takes its bound.
* A result outside the bound is a `type_variable` error on the node.

After binding, the node is checked exactly like a node declared with those concrete types,
and the engine validates the produced values against them. Nothing is converted. The
validation report lists the resolved types under `port_types` (keys `in:<port>` and
`out:<port>`), which the editor shows on the ports.

`Node.bind(bindings)` returns the cached subclass with `$T` replaced, for example
`First.bind({"T": "core.int"})`; missing variables take their bound. Use it in tests to check
a node with a concrete type.

### 16.3 Aliases and migration

When a node moves to another extension or gets a new identifier, keep old workflows loading:

* List the old identifiers in `aliases = ("acme.old_first",)` on the new class.
* Every load path (editor, server, CLI, headless API) normalizes the workflow: aliased types
  are rewritten to the current identifier, including inside subgraph definitions, and
  requirements on extensions that are no longer used and not installed are dropped.
* Override the class method `migrate(old_type, parameters)` to translate parameters. The
  default returns them unchanged. Raising `ParameterError` leaves the instance as it was, and
  validation reports `migration_failed`.
* Port names must stay the same, since connections refer to them.
* A registered identifier always wins over an alias of the same name.
  `app.nodes.canonical(identifier)` and `app.nodes.aliases()` expose the mapping.

### 16.4 JSON and type parameters

* `Parameter("json", default=...)` holds any JSON value: null, booleans, numbers, strings,
  lists and objects. The editor shows a JSON text area. Serialized values are limited to
  `JSON_LIMIT` (1,000,000 characters), object keys must be strings, and the node receives a
  plain copy, so mutating it does not change the stored parameter.
* `Parameter("type", default="")` holds a registered type id. The editor offers the
  registered types; empty or `"auto"` means infer when the parameter pins a type variable.

## 17. Live resources and streams

Processes, connections, devices and database handles are opened by one node and used by
others. The SDK gives them one shape so every extension behaves the same.

### 17.1 Resource handles

```python
from quanta.sdk import Input, Node, Output, Parameter, Resource, resource_type

class Port(Resource):
    kind = "acme-port"

    def __init__(self, native, label):
        super().__init__(label)
        self.native = native

    def _release(self):
        self.native.close()

PORT = resource_type("acme.port", Port, "Acme port")   # register with api.register_type(PORT)

class OpenPort(Node):
    identifier = "acme.open_port"
    outputs = {"port": Output("acme.port")}
    parameters = {"name": Parameter("string", default="")}

    def process(self, inputs, ctx):
        port = ctx.own(Port(open_native(self.parameters["name"]), self.parameters["name"]))
        return {"port": port}

class Write(Node):
    identifier = "acme.write"
    inputs = {"port": Input("acme.port"), "data": Input("core.bytes")}

    def process(self, inputs, ctx):
        with inputs["port"].use(timeout=5) as port:
            port.native.write(inputs["data"])
```

* Subclass `Resource`, set `kind`, keep the native object as an attribute and free it in
  `_release()`. Add inspector fields by overriding `info()`.
* `resource_type(id, cls, display_name, ...)` returns a `TypeDef` whose parent is
  `core.resource`, with an `isinstance` validator, metadata and a preview. Inputs typed
  `core.resource` accept every handle type.
* Handles pass by reference. `copy`/`deepcopy` return the same handle and pickling raises,
  so a live handle never ends up in a file. Parameters cannot hold handles.

### 17.2 Ownership and cleanup

* `ctx.own(resource)` makes the calling node the owner. The engine closes owned resources
  that are still open when the run ends, whether it completed, failed or was cancelled: after
  every `teardown()`, newest first. Owning the same handle from a second node fails.
* A node that receives a handle on an input does not own it. A Close node may still close
  it explicitly; everyone else sees a closed handle from then on.
* A fresh run opens fresh resources: a handle never outlives its run, and independent node
  instances never share one unless the graph passes it between them.
* An owner may close earlier, in `teardown()` or on an event. `close()` is idempotent and
  thread-safe, and `_release()` runs exactly once; errors in it are logged.

### 17.3 Validity, concurrency and errors

* `closed` and `reason` describe the state; `check()` raises `ResourceClosed`, a
  `NodeError`, so using a closed handle fails the node and fires `@error` like any error.
* `with handle.use(timeout=None):` checks the handle, then holds its lock for one operation.
  Operations on one handle from several nodes are serialized; `ResourceBusy` is raised when
  the timeout expires. Keep operations short so readers and writers interleave.
* Call `invalidate(reason)` when the native handle fails for good (a device was unplugged):
  it closes the handle with that reason, and later users get `ResourceClosed`.
* Cancellation: override `interrupt()` to make a blocking call in another thread return early
  (for example `cancel_read()`), and call it from the node's `cancel()`. It must not close
  the handle, since the node may not own it.
* Closing while in use: `close()` from another thread (a Close node, run cancellation)
  first calls `interrupt()`. If no `use()` block holds the lock, `_release()` runs at once;
  otherwise it runs when the holder leaves `use()`, so the native object is never freed under
  a running call. Set `release_waits_for_use = False` when the native library allows closing
  from another thread to unblock a read (pyserial does). Either way `closed` is true
  immediately and `_release()` runs once.
* On cancel the engine calls `cancel()` on every streaming node and `interrupt()` on every
  live handle in the run, then waits for worker threads. If threads are still blocked after
  a short grace period (about 3 s), it force-closes every resource in the run and waits again,
  so a call stuck in native code cannot hang the run forever.

### 17.4 Streams

A node that reads continuously from a handle (process output, a serial port, a socket) sets
`streaming = True` and starts a stream from `process()`:

```python
class Receive(Node):
    identifier = "acme.receive"
    streaming = True
    inputs = {"port": Input("acme.port")}
    outputs = {"data": Output("core.bytes")}
    event_outputs = {"received": EventOutput()}

    def process(self, inputs, ctx):
        port = inputs["port"]

        async def body(stream):
            while not stream.cancelled and not port.closed:
                data = await stream.run_blocking(port.native.read, 0.1)   # short timeout
                if data:
                    await stream.emit({"data": data}, {"received": len(data)})
        self.stream = ctx.stream(body)
```

* `ctx.stream(fn)` starts `async fn(stream_context)` once the activation's own results are
  delivered downstream, so a stream emission never overtakes the result of the activation
  that opened it. If the activation fails, the stream never starts. A stream opened later
  (from a callback after `process()` returned) starts at once.
* `await stream.emit(outputs, events)` publishes like a source emission: data first, then
  events.
* `await stream.run_blocking(fn, *args)` runs a blocking call in a worker thread that the
  engine waits for before teardown. Use short timeouts so cancellation takes effect quickly.
* The stream ends when `fn` returns, when the returned `Stream`'s `cancel()` is called (it is
  thread-safe), or when the run stops. An exception fails the node and fires `@error`.
* A running stream keeps a finite run alive, the same way a running source does.
* Streaming nodes need realtime mode, like realtime sources: `auto` mode picks realtime, and
  forcing deterministic mode is a `nondeterministic_source` error.

Buffering, backpressure, drop counters, timestamps and threading conventions for streams are in
[TIMING.md section 13](TIMING.md#13-streaming-and-performance-conventions). The `quanta-process`,
`quanta-serial`, `quanta-network` and `quanta-files` (File Watch) extensions are complete examples;
`quanta-audio` (a driver callback thread) and `quanta-video` (a grabber thread) show how to
hand data from a foreign thread to a stream through a bounded queue.
