# quanta-audio

Microphones, speakers and audio files. Dependencies: `numpy`, `sounddevice` (0.4.6+,
PortAudio; the wheels bundle it on Windows and macOS, Linux needs `libportaudio2`) and
`soundfile` (0.12+, libsndfile). Requires `quanta.numpy`. Capability: `hardware`.

Types: `quanta.audio.block` (samples plus sample rate, time, sequence, frame index and
dropped frames) and `quanta.audio.stream` (a live microphone or speaker handle).

## Nodes

| Node | Identifier | Notes |
|---|---|---|
| Audio Device List | `quanta.audio.devices` | PortAudio devices (index, name, host API, channels, default rate and latencies) and the simulated ones; `error` says why PortAudio could not be queried |
| Microphone Input | `quanta.audio.microphone` | streaming; outputs `block`, `samples` and the `stream`; events `started`, `received`, `overflow`, `stopped`; `max_blocks` stops and closes the device |
| Speaker Output | `quanta.audio.speaker` | plays blocks or samples; opens with the data's rate and channels; mono is copied to every channel; `when_full`; drains at the end of a run |
| Audio File Read | `quanta.audio.file_read` | WAV, FLAC, OGG, AIFF and more; `start`, `frames`, `dtype` |
| Audio File Write | `quanta.audio.file_write` | appends for the whole run; `format`, `subtype` (PCM_16, FLOAT, ...); refuses to overwrite unless `overwrite` |
| Audio Buffer | `quanta.audio.buffer` | sliding window of `frames`, output every `hop` frames, `wait_full`; extra hops in one block are counted as `skipped_windows` |
| Audio Stream Info | `quanta.audio.info` | rate, channels, block size, format, device, latencies and loss counters of a stream and/or a block |

Common device parameters: `device` (empty = default, an index, part of a name, or `sim://...`),
`sample_rate`, `channels`, `block_size` (0 lets the driver choose), `sample_format` (float32,
int32, int16, int8, uint8), `latency` (low or high).

## Buffers, overflow and the callback

The PortAudio callback runs on the driver's thread and never blocks or touches the workflow:

* **Input**: each callback copies its block (the driver reuses the buffer) into a queue of
  `queue_blocks`. When the workflow falls behind, `overflow` decides: `drop_oldest` (keep the
  newest audio) or `drop_newest`. Each drop is counted in `dropped_blocks`, and the next
  block's `frame` index and `dropped` field show the gap. Driver overflows (samples lost in
  the device) are counted as `overflows` and fire `overflow`.
* **Output**: blocks go into a playback buffer of `buffer_seconds`. The callback takes frames
  with a non-blocking lock attempt; when the buffer is empty or busy it plays silence
  (`silent_frames`). When the buffer is full, `when_full` waits up to `timeout`
  (backpressure), or drops the newest or oldest frames (`dropped_frames`). With `drop_newest`
  a single write larger than the whole buffer is dropped entirely. At the end of a run that
  was not cancelled, `drain` waits for the buffer to empty and then stops the stream, which
  lets the driver play out the audio it already holds; a cancelled run aborts at once.

Samples are NumPy arrays of shape (frames, channels), read-only. Float samples are in [-1, 1).

## Simulated devices

`sim://sine?frequency=440&amplitude=0.5`, `sim://noise?seed=1`, `sim://silence`,
`sim://chirp?start=100&stop=4000&period=2` for input; `sim://null` for output (keeps the last
`keep` seconds for inspection). Options for every input: `stall_every`/`stall` (late
callbacks), `overflow_every` (reported driver overflows). They run the same callback, queue and
policy code as real devices, paced in real time.

## Tested and untested

`tests/test_audio_extension.py` (simulated devices only) covers continuous frame indices and
timestamps, both queue policies, driver overflow reporting, playback with drain, the playback
buffer policies, that the output callback does not wait for a held lock, WAV round trips at
PCM_16 and FLOAT, the sliding buffer and sample conversions. **Not verified on real
hardware**: real microphones and speakers, device names on Linux and macOS, ASIO and WASAPI
exclusive mode, latency figures.
