# quanta-time

Timestamps, monotonic time, calendar dates with time zones, a stopwatch, a timer and
wall-clock schedules. No dependencies. Requires `quanta.timing`, which holds the clocks.

## Nodes

| Node | Identifier | Notes |
|---|---|---|
| Current Timestamp | `quanta.time.now` | Unix seconds, ISO text and milliseconds; `source = activation` takes the time of the triggering value or event (virtual time in a simulation, original time in a replay) |
| Monotonic Time | `quanta.time.monotonic` | monotonic seconds and nanoseconds, `perf_counter`, `elapsed` since the first activation |
| DateTime | `quanta.time.datetime` | components of a timestamp in a zone (year to second, weekday, day of year, ISO week, UTC offset), or a timestamp from components |
| DateTime Format | `quanta.time.format` | `iso` (`Z` for UTC), `unix`, `unix_ms` or a strftime pattern |
| DateTime Parse | `quanta.time.parse` | `iso`, `unix`, `unix_ms` or a strptime pattern; text without an offset is read in `timezone`; `on_error = invalid` returns `valid = false` |
| Stopwatch | `quanta.time.stopwatch` | `start`, `stop`, `lap`, `reset`, `read`; accumulates across stop and start; `clock = event` measures event timestamps (virtual time) |
| Timer | `quanta.time.timer` | fires `delay` after `start` (the payload can override it); `repeat` without drift; `cancel`; restart or ignore while running; `autostart` |
| Scheduled Event | `quanta.time.schedule` | realtime source: an interval aligned to the clock, once `at` an ISO time, or `daily` at HH:MM[:SS] in a zone (follows daylight saving); late firings are skipped and counted as `missed` |

Controllable clocks, in `quanta.timing` (the existing Virtual Clock was extended in place, so
existing workflows load unchanged and there is one Virtual Clock):

| Node | Identifier | Notes |
|---|---|---|
| Virtual Clock | `quanta.timing.virtual_clock` | virtual source. Defaults unchanged (10 ticks, 1 s apart, as fast as possible). New: `pause`, `resume`, `step`, `advance` (seconds), `advance_to` (timestamp), `reset`, `set_rate`; `mode = step`; `autostart`; `rate` (virtual seconds per wall second, 0 = unpaced); `idle_timeout`; a `state` event after each control |
| Step Clock | `quanta.timing.step_clock` | a Virtual Clock in step mode: first tick at start, then one tick per `step` event, typically the last node's `@done` |
| Accelerated Clock | `quanta.timing.accelerated_clock` | realtime source: tick `i` carries virtual time `start + i * interval` and is emitted after `i * interval / speed` wall seconds; `pause`, `resume`, `set_speed`; `sync = ack` waits for `ack` before each tick |
| Realtime Clock | `quanta.timing.realtime_clock` | unchanged |

Time zones: `UTC`, `local`, offsets (`+02:00`, `-0530`, `UTC+2`) and IANA names
(`Europe/Berlin`). IANA names need the system zone database; on Windows install `tzdata`
(`pip install tzdata`), otherwise the node fails with that hint.

## Which clock each operation uses

| Operation | Wall clock (`time.time`) | Monotonic (`time.monotonic`) | Virtual |
|---|---|---|---|
| Current Timestamp, `source = wall` | yes | | |
| Current Timestamp, `source = activation` | | | the triggering value's time |
| Monotonic Time | | yes | |
| DateTime without input | yes (now) | | |
| DateTime, Format, Parse with input | | | pure conversions |
| Stopwatch, `clock = monotonic` | | yes | |
| Stopwatch, `clock = event` | | | event timestamps |
| Timer delays and repeats | | yes | |
| Scheduled Event firing times | yes, re-checked every 0.5 s so clock changes apply | | |
| Virtual Clock and Step Clock tick times | | pacing only, with `rate > 0` | yes |
| Accelerated Clock tick times | `wall` output | pacing | `time` output |
| Realtime Clock | tick times | pacing | |

## Simulation versus accelerated event generation

Virtual Clock and Step Clock are virtual sources. In deterministic mode (the default when all
sources are virtual), the engine processes each tick and everything it causes, including
asynchronous nodes, before the clock may emit the next one. That is genuine simulation: a
faster clock never overtakes downstream work. `rate` only adds wall-clock pacing.

Accelerated Clock is a realtime source. It produces ticks quickly on the wall clock and does
not wait for downstream work, so a slow node sees ticks queue up or get dropped under its busy
policy. For completion-driven advancement either use Step Clock (wire `@done` of the last node
to `step`) or set `sync = ack` and wire `@done` to `ack`; `ack_timeout` bounds the wait and
counts `ack_timeouts`.

A paused or step-mode clock keeps the run alive while it waits. End such runs with `count`,
`idle_timeout`, or by stopping the run.

## Tests

`tests/test_time_extension.py`: unchanged Virtual Clock defaults, completion-driven Step Clock
through an async node, every Virtual Clock control from outside the run, rate pacing, the
Accelerated Clock's speed and acknowledgement, timestamps, components, format and parse round
trips with offsets, named-zone handling, the stopwatch in virtual time, the timer (repeat,
restart, cancel) and scheduled events (aligned interval, a missed absolute time, daily times).
