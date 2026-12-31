# QUANTA recording

Record any workflow values with their timestamps and play them back, so the same processing
workflow can run on live or on recorded data.

| Node | Identifier | What it does |
|---|---|---|
| Recorder | `quanta.recording.recorder` | Records every new value on its inputs, one channel per input. |
| Replay | `quanta.recording.replay` | Plays a recording back: original timing, faster, slower, unpaced, stepped or clock-driven, with seek and loop. |
| Recording Info | `quanta.recording.info` | Channels, types, counts, duration, size, dropped values, status. |
| Recording Seek | `quanta.recording.seek` | The value of every channel at a position (random access). |
| Recording Export | `quanta.recording.export` | CSV, JSON Lines or JSON for other tools. |

No extra Python packages. Paths are relative to `settings.files.base_directory` (default: the
working directory), like the files extension.

## Live or recorded: the pattern

1. Record: connect the live source's outputs to a Recorder. Add one input per channel and
   name it like the output (for example `frame`, `level`). Wire the source's `@done` (or a
   button) to the Recorder's `stop`.
2. Replay: replace the live source by a Replay and give it outputs with the same names. Each
   record is published on the output named like its channel, plus `value`, `channel`, `time`
   and `position`. Nothing downstream changes.

## Storage

A recording is a directory:

```
recording/
  manifest.json        format, version, status, channels with types and counts, chunks,
                       records, bytes, disk_bytes, dropped, unserializable, t0, t1, duration
  chunk-00000.jsonl    {"t": time, "p": position, "c": channel, "s": sequence, "v": value}
  chunk-00001.jsonl.gz (with compress)
```

* `t` is the value's own time (virtual time in deterministic runs, wall-clock Unix seconds in
  realtime runs) or, with `time = wall`, the arrival time. `p` is seconds since the first
  record.
* Chunks rotate after `chunk_records` records or `chunk_mb` megabytes, so long recordings stay
  seekable and a crash loses at most the chunk being written. The manifest is rewritten on
  every rotation, flush and stop. A recording that was never stopped has `status =
  recording`; the reader still finds its unlisted chunks and skips a truncated last line.
* Values are encoded with the SDK's `ValueCodec`: JSON-native values stay readable, other
  values go through their type's registered `serialize` (NumPy arrays, audio blocks, video
  frames, files, events and any extension type that declares one). Values without a
  serializer, and live resources such as camera or serial handles, are counted as
  `unserializable` and skipped; nothing is pickled.
* Writes happen on a background thread. When the disk cannot keep up, values beyond
  `max_queue` are dropped and counted (`dropped`), never blocking the workflow.
* Recordings are safe to open from untrusted sources: only JSON is parsed, only registered
  deserializers run, unknown types are refused, and only `chunk-NNNNN.jsonl[.gz]` files inside
  the directory are read, whatever the manifest says.

Video is stored as raw pixels (base64 in JSON), which is lossless but large: about 1.2 MB per
640x480 frame. For long video recordings use Video File Write and record the metadata here.

## Recorder

| Parameter | Default | Meaning |
|---|---|---|
| `path` | `recordings/recording` | Directory. |
| `autostart` | true | Start with the first value; otherwise wait for `start`. |
| `existing` | `new` | Directory already holds a recording: `new` uses `path-2`, `path-3`...; `overwrite` deletes the old recording's files only; `error` fails. |
| `time` | `value` | `value` = each value's own time; `wall` = arrival on the wall clock. |
| `compress` | false | gzip chunks. |
| `chunk_records`, `chunk_mb` | 10000, 64 | Chunk rotation. |
| `max_queue` | 10000 | Records waiting for the disk before new ones are dropped. |
| `metadata` | `{}` | Stored in the manifest. |

Events: `start`, `stop` (finish; publishes `path` and `info`, fires `stopped`), `flush` (write
everything queued; publishes `info`). A `start` after a `stop` begins a new recording; values
in between are counted as `ignored`. Counters: `records`, `dropped`, `unserializable`,
`ignored`, `recordings`. The run's end also finishes an open recording.

## Replay

Replay is a `virtual` source. Its emission time is `start_time` plus the recorded spacing and
never moves back (seek and loop restart the spacing). In deterministic mode every record and
everything it causes downstream, asynchronous nodes included, finishes before the next one.

| Parameter | Default | Meaning |
|---|---|---|
| `path` | `recordings/recording` | Recording directory. |
| `channels` | (all) | Comma-separated channels to play. |
| `speed` | 1 | Wall-clock pacing: 1 = original timing, 2 = twice as fast, 0.5 = half speed, 0 = as fast as the workflow allows. Changeable at runtime (`set_speed`). |
| `mode` | `free` | `step`: one record per `step` event. |
| `autostart` | true | `free`: play at once; `step`: play the first record. |
| `start`, `end` | 0, 0 | Range in seconds of position; `end` 0 = to the end. |
| `loop`, `loops` | false, 0 | Start again at `start` (`loops` passes; 0 = until stopped). |
| `tick_seconds` | 1 | Seconds of recording played per `tick` event. |
| `start_time` | 0 | Virtual time of the first record. |
| `idle_timeout` | 0 | End after this many wall seconds paused or waiting. |

Control events: `pause`, `resume`, `step` (payload: count), `advance` (payload: seconds of
recording to play now), `tick` (plays `tick_seconds`; connect a Virtual Clock's `tick` for
external clock control), `seek` (payload: position), `restart`, `set_speed`. Event outputs:
`record` (per record), `end` (each time the end is reached; payload: pass number), `state`.

Completion-driven playback: `mode = step`, then wire the last node's `@done` to `step`.

## Recording Seek

`position` in, `values` (channel -> value), `time` and `found` out, plus outputs named like
channels. `match = previous` takes the latest record at or before the position, `nearest` the
closest. The index (positions and file offsets, no values) is built on first use; values are
read from disk on demand, so a long recording costs little memory. Seeking in compressed
chunks is slower (gzip decompresses from the chunk start).

## Recording Export

Formats `csv` (columns time, position, channel, sequence, value; non-scalar values as JSON),
`jsonl` and `json`. Arrays become nested lists up to `max_elements` elements and a shape
summary above that; audio blocks, video frames and other registered types export their
metadata. The recording stays the lossless copy. The default output is `export.<format>` in
the recording directory.

## Limitations

* One writer per recording directory; two Recorders must use different paths.
* Records are stored in arrival order. Values whose timestamps arrive out of order (from
  independent realtime sources) keep their timestamps, but positions never go below 0 and
  Replay never waits for a negative gap.
* No random-access index file: Replay seeks by skipping whole chunks (using their position
  range from the manifest) and then lines.
