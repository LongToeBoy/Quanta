# QUANTA extension catalog

Every extension that ships in `extensions/`, its nodes, dependencies, custom data types and test
coverage. The tables below are generated from the running registry (the node summaries are the
first sentence of each node's description), so they match what the editor's palette shows. The
README linked from each section has configuration, limitations and usage examples where the
extension has one; the [user guide](USER_GUIDE.md) lists the example workflows that use them.

**Optional dependencies.** An extension whose Python dependency is missing fails to load on its
own: the core and every other extension still start, and Extensions in the editor shows the import
error. To use them, install the packages from the table below into QUANTA's environment, for
example `pip install pyserial numpy sounddevice soundfile opencv-python-headless websockets h11
paho-mqtt msgpack`, plus `pyusb hidapi` for USB and HID (both optional within `quanta.usb`).
Extensions installed through **Extensions → Install** get their declared dependencies from the
reviewed install plan instead.

**Tested versus untested.** "Automated" means the extension's behavior is covered by the pytest
suite on this machine (Windows, Python 3.13) using local servers, temporary files and simulated
devices. Physical hardware (serial ports, USB and HID devices, audio interfaces, cameras) and other
operating systems have not been verified; see [manual tests with real hardware](USER_GUIDE.md#manual-tests-with-real-hardware).

**Aliases.** Nodes that were merged into a more general extension keep their old identifiers as
aliases, so existing workflows load unchanged; the alias is listed next to the node it resolves to.

Generated from the loaded registry: 28 bundled extensions, 471 nodes, 34 custom data types.

| Extension | Nodes | Types | Python dependencies | Capabilities |
|---|---|---|---|---|
| [`quanta.audio`](#quantaaudio) | 7 | 2 | `numpy>=1.24`, `sounddevice>=0.4.6`, `soundfile>=0.12` | hardware |
| [`quanta.binary`](#quantabinary) | 22 | 0 | none | - |
| [`quanta.code`](#quantacode) | 1 | 0 | none | code_execution |
| [`quanta.collections`](#quantacollections) | 26 | 0 | none | - |
| [`quanta.controls`](#quantacontrols) | 9 | 0 | none | - |
| [`quanta.demo`](#quantademo) | 4 | 0 | none | - |
| [`quanta.features`](#quantafeatures) | 29 | 2 | `numpy>=1.24`, `pyarrow>=14` | - |
| [`quanta.files`](#quantafiles) | 16 | 0 | none | filesystem |
| [`quanta.http`](#quantahttp) | 1 | 1 | `httpx>=0.27,<1` | network |
| [`quanta.logic`](#quantalogic) | 21 | 0 | none | - |
| [`quanta.marketdata`](#quantamarketdata) | 23 | 3 | `pyarrow>=14`, `numpy>=1.24`, `huggingface_hub>=0.24` | filesystem, network |
| [`quanta.math`](#quantamath) | 41 | 0 | none | - |
| [`quanta.network`](#quantanetwork) | 21 | 8 | `websockets>=13`, `h11>=0.14`, `paho-mqtt>=2.0` | network |
| [`quanta.numpy`](#quantanumpy) | 44 | 1 | `numpy>=1.24` | - |
| [`quanta.parquet`](#quantaparquet) | 17 | 3 | `pyarrow`, `numpy` | filesystem |
| [`quanta.process`](#quantaprocess) | 9 | 1 | none | subprocess |
| [`quanta.recording`](#quantarecording) | 5 | 0 | none | filesystem |
| [`quanta.serial`](#quantaserial) | 10 | 1 | `pyserial>=3.5` | hardware |
| [`quanta.serialization`](#quantaserialization) | 6 | 0 | `msgpack>=1.0,<2` | - |
| [`quanta.sqlite`](#quantasqlite) | 10 | 1 | none | filesystem |
| [`quanta.state`](#quantastate) | 14 | 0 | none | - |
| [`quanta.string`](#quantastring) | 22 | 0 | none | - |
| [`quanta.time`](#quantatime) | 8 | 0 | none | - |
| [`quanta.timing`](#quantatiming) | 6 | 0 | none | - |
| [`quanta.torch`](#quantatorch) | 60 | 7 | `torch`, `numpy>=1.24` | filesystem, hardware |
| [`quanta.usb`](#quantausb) | 13 | 2 | none | hardware |
| [`quanta.video`](#quantavideo) | 11 | 2 | `numpy>=1.24`, `opencv-python-headless>=4.8` | hardware |
| [`quanta.visualization`](#quantavisualization) | 15 | 0 | `numpy>=1.24` | - |

## quanta.audio

Audio acquisition and playback: list devices, microphone input as a stream of audio blocks, speaker output, audio file read and write (WAV, FLAC, OGG and more through libsndfile), a sliding audio buffer and stream information. Sample rate, channels, block size, sample format, device selection and latency metadata. Bounded buffers with explicit overflow policies; the audio callback never blocks. Includes simulated devices (sim://) for testing without hardware. Samples are NumPy arrays.

Version 0.1.0; folder `extensions/quanta-audio/`; [README](../extensions/quanta-audio/README.md).

- Python dependencies: `numpy>=1.24`, `sounddevice>=0.4.6`, `soundfile>=0.12`
- Requires extensions: `quanta.numpy`
- Custom types: `quanta.audio.block`, `quanta.audio.stream`
- Tested: Automated with simulated devices (sim://sine, noise, chirp, silence, null) and sound files. Real PortAudio devices: manual only.

| Node | Name | Summary |
|---|---|---|
| `quanta.audio.devices` | Audio Device List | Audio devices known to PortAudio (index, name, host API, channel counts, default sample rate and latencies) plus the simulated devices. |
| `quanta.audio.microphone` | Microphone Input | Captures audio as a stream of blocks (a streaming node; starts when the run starts and restarts on @exec). |
| `quanta.audio.speaker` | Speaker Output | Plays audio blocks or sample arrays. |
| `quanta.audio.file_read` | Audio File Read | Reads an audio file (WAV, FLAC, OGG/Vorbis, AIFF and the other formats of libsndfile; MP3 with libsndfile 1.1 or later). |
| `quanta.audio.file_write` | Audio File Write | Writes audio blocks or sample arrays to a file. |
| `quanta.audio.buffer` | Audio Buffer | A sliding window over incoming audio: keeps the last ``frames`` frames and outputs them as one array (oldest first), for example to feed an FFT. |
| `quanta.audio.info` | Audio Stream Information | Information about an audio stream handle and/or an audio block: sample rate, channels, block size, sample format, device, input and output latency (seconds), and the loss counters (driver overflows and underflows, dropped blocks and frames). |

## quanta.binary

Bytes manipulation, struct packing and unpacking, hex and base64, integer/bytes conversion, bitwise operations and checksums (CRC-8/16/32, Adler-32, sum, XOR). Standard library only.

Version 0.1.0; folder `extensions/quanta-binary/`.

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.binary.constant` | Bytes | Publishes configured bytes, written as hex ("de ad be ef"), UTF-8 text or base64. |
| `quanta.binary.concat` | Bytes Concatenate | The inputs joined in port order. |
| `quanta.binary.slice` | Bytes Slice | ``data[start:stop]``; ``stop`` null means the end; negative values count from the end. |
| `quanta.binary.length` | Bytes Length | Number of bytes. |
| `quanta.binary.split` | Bytes Split | Splits bytes into a list: at every occurrence of ``separator`` (hex), or into chunks of ``size`` bytes (the last may be shorter). |
| `quanta.binary.hex_encode` | Hex Encode | Bytes as hexadecimal text, optionally with a separator between bytes. |
| `quanta.binary.hex_decode` | Hex Decode | Hexadecimal text to bytes. |
| `quanta.binary.base64_encode` | Base64 Encode | Bytes as base64 text (standard or URL-safe alphabet). |
| `quanta.binary.base64_decode` | Base64 Decode | Base64 text to bytes. |
| `quanta.binary.pack` | Binary Pack | Packs the inputs (in port order) into bytes with a struct ``format``. |
| `quanta.binary.unpack` | Binary Unpack | Unpacks bytes with a struct ``format`` starting at ``offset``. |
| `quanta.binary.int_to_bytes` | Integer to Bytes | An integer as ``length`` bytes with explicit byte order and signedness. |
| `quanta.binary.bytes_to_int` | Bytes to Integer | Bytes read as one integer with explicit byte order and signedness. |
| `quanta.binary.byteswap` | Swap Byte Order | Byte-order conversion: reverses the byte order within each ``width``-byte word (2 for 16-bit, 4 for 32-bit, 8 for 64-bit values). |
| `quanta.binary.and` | Bitwise AND | a & b. |
| `quanta.binary.or` | Bitwise OR | a \| b. |
| `quanta.binary.xor` | Bitwise XOR | a ^ b. |
| `quanta.binary.not` | Bitwise NOT | Inverts every bit of a ``width``-bit unsigned value (e.g. |
| `quanta.binary.shift_left` | Left Shift | value << bits, masked to ``width`` bits when set. |
| `quanta.binary.shift_right` | Right Shift | value >> bits (arithmetic: a negative value stays negative), masked to ``width`` when set. |
| `quanta.binary.extract_bits` | Extract Bits | Bit extraction: ``count`` bits starting at bit ``offset`` (bit 0 = least significant), as an unsigned integer. |
| `quanta.binary.checksum` | CRC / Checksum | CRC or checksum of bytes. |

## quanta.code

Python Code node with a user-defined interface. Code is NOT sandboxed: it runs with the full permissions of the QUANTA process, and imported workflows need explicit trust before they run.

Version 0.1.0; folder `extensions/quanta-code/`.

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.code.python` | Python Code | Run your own Python for each activation. |

## quanta.collections

List and dictionary nodes: construct, access, modify (always on a copy), sort, filter, zip and unpack into ports. Standard library only.

Version 0.1.0; folder `extensions/quanta-collections/`.

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.collections.make_list` | Make List | List constructor: one item per input, in port order. |
| `quanta.collections.append` | Append | A copy of the list with ``item`` added at the end. |
| `quanta.collections.extend` | Extend | A new list: the items of ``list`` followed by the items of ``other``. |
| `quanta.collections.insert` | Insert | A copy of the list with ``item`` inserted before ``index`` (input or parameter). |
| `quanta.collections.remove` | Remove | A copy of the list without one item: the first item equal to ``item`` (by value), or the item at index ``item`` (by index). |
| `quanta.collections.get` | Get by Index | The item at ``index``. |
| `quanta.collections.set` | Set by Index | A copy of the list with the item at ``index`` replaced. |
| `quanta.collections.slice` | Slice | ``list[start:stop:step]``. |
| `quanta.collections.length` | Length | Number of items of a list, dict, string or bytes value. |
| `quanta.collections.sort` | Sort | A sorted copy. |
| `quanta.collections.reverse` | Reverse | A copy in reverse order. |
| `quanta.collections.contains` | Contains | True when the list has an item equal to ``item``. |
| `quanta.collections.filter` | Filter | Keeps the items for which ``item <op> value`` holds (``truthy``, ``is_null`` and ``not_null`` ignore ``value``). |
| `quanta.collections.unpack` | Unpack List | Publishes the list's items on the outputs, in port order. |
| `quanta.collections.range` | Range | The integers start, start + step, ... |
| `quanta.collections.zip` | Zip | Pairs up the input lists item by item: [[a0, b0], [a1, b1], ...]. |
| `quanta.collections.make_dict` | Make Dictionary | Dictionary constructor: one entry per input, keyed by the input's name. |
| `quanta.collections.dict_get` | Get Value | The value under ``key``. |
| `quanta.collections.dict_set` | Set Value | A copy of the dict with ``key`` set to ``value``. |
| `quanta.collections.dict_remove` | Remove Key | A copy of the dict without ``key``. |
| `quanta.collections.dict_contains` | Contains Key | True when the dict has ``key``. |
| `quanta.collections.dict_keys` | Keys | The keys, in insertion order. |
| `quanta.collections.dict_values` | Values | The values, in key order. |
| `quanta.collections.dict_items` | Items | [key, value] pairs, in key order. |
| `quanta.collections.dict_merge` | Merge | A new dict with the entries of all inputs; later inputs win on equal keys. |
| `quanta.collections.dict_unpack` | Unpack Dictionary | Publishes the values of selected keys on outputs named after them. |

## quanta.controls

Interactive controls for operating workflows: Push Button, Toggle Switch, Checkbox, Slider, Knob, Numerical Input, Text Input, Dropdown and Radio Selection. Each emits typed values (bool, float, string, index) or events through ordinary ports, keeps its value in a runtime-mutable parameter, emits its starting value at run start (configurable), and then on change or on every set. Widgets are drawn on the node in the editor and on the dashboard; values arrive as set events, so headless runs and scripts can drive the same controls.

Version 0.1.0; folder `extensions/quanta-controls/`; [README](../extensions/quanta-controls/README.md).

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.controls.button` | Push Button | A momentary button: every press fires ``pressed`` and emits the press count. |
| `quanta.controls.toggle` | Toggle Switch | An on/off switch emitting a bool. |
| `quanta.controls.checkbox` | Checkbox | A checkbox emitting a bool (a Toggle Switch drawn as a checkbox). |
| `quanta.controls.slider` | Slider | A number between ``minimum`` and ``maximum`` in steps of ``step``. |
| `quanta.controls.knob` | Knob | A rotary knob: a Slider drawn as a dial. |
| `quanta.controls.number` | Numerical Input | A typed number, emitted when submitted (Enter or leaving the field). |
| `quanta.controls.text` | Text Input | A line (or block) of text, emitted on Enter / leaving the field, or while typing (``live``). |
| `quanta.controls.dropdown` | Dropdown | One of ``options``; emits the option and its index. |
| `quanta.controls.radio` | Radio Selection | One of ``options`` as radio buttons (a Dropdown drawn as a list). |

## quanta.demo

Trivial infrastructure test fixtures. Not a domain library.

Version 0.1.0; folder `extensions/quanta-demo/`; [README](../extensions/quanta-demo/README.md).

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.demo.display` | Display | Shows the incoming value in the run log / UI. |
| `quanta.demo.wait` | Wait | Asynchronously waits, then passes its input through. |
| `quanta.demo.fail` | Fail | Always fails. |
| `quanta.demo.random` | Random | Seeded uniform random float in [minimum, maximum). |

## quanta.features

Causal market features (returns, volatility, volume, averages, candle shape, cyclic time) with identical batch and streaming results, feature stacking, and training-sequence construction: windows, prediction targets, chronological split with purge and embargo, batches, validation.

Version 0.1.0; folder `extensions/quanta-market-features/`; [README](../extensions/quanta-market-features/README.md).

- Python dependencies: `numpy>=1.24`, `pyarrow>=14`
- Requires extensions: `quanta.marketdata`, `quanta.numpy`
- Custom types: `quanta.features.samples`, `quanta.features.series`
- Tested: Automated on synthetic fixtures (tests/test_market_features_extension.py); examples in tests/test_market_examples.py.

| Node | Name | Summary |
|---|---|---|
| `quanta.features.batch` | Batch Builder | Turns a sample set into arrays: x [B, T, F] float32 (NaN where invalid, or 0 with ``fill_invalid``), y [B, H] float32 and the validity masks. |
| `quanta.features.candle_body` | Candle Body | Signed body: ln(C/O) (log) or (C-O)/(H-L) (fraction). |
| `quanta.features.candle_range` | Candle Range | ln(H/L): the full range of the candle. |
| `quanta.features.cyclic_time` | Cyclic Time Encoding | sin and cos of calendar cycles of the candle's START time in a time zone (minute_of_day, hour_of_day, day_of_week, day_of_month, day_of_year, month); two columns per cycle. |
| `quanta.features.ema` | Exponential Moving Average | EMA_t = a x_t + (1-a) EMA_{t-1}, seeded with the first value; valid from min_periods values (0 = span). |
| `quanta.features.ew_volatility` | Exponentially Weighted Volatility | sigma_t from sigma^2_t = (1-a) sigma^2_{t-1} + a r_t^2, r_t the log return of the close, seeded with the first return's square; valid after min_periods returns. |
| `quanta.features.log_relative_volume` | Log Relative Volume | ln((V_t + s) / (mean(V_{t-w..t-1}) + s)) with smoothing s, so a zero volume stays finite. |
| `quanta.features.log_return` | Log Return | r_t = ln(C_t / C_{t-lag}) within an instrument segment. |
| `quanta.features.lower_wick` | Lower Wick | ln(min(O,C) / L) or its fraction of the range. |
| `quanta.features.ma_distance` | Moving Average Distance | ln(C_t / MA_t), MA an SMA (including the current close) or an EMA. |
| `quanta.features.metadata` | Feature Metadata | Describes a feature series: names, configuration and warm-up per feature, valid counts, first valid row and the segment policy. |
| `quanta.features.ohlc_log_returns` | OHLC Log Returns | ln(O_t/C_{t-1}), ln(H_t/C_{t-1}), ln(L_t/C_{t-1}) and ln(C_t/C_{t-1}): every price relative to the PREVIOUS close, so the open's overnight jump is kept. |
| `quanta.features.preview` | Feature Preview | First rows of a feature series as text, a table (timestamp, key and one column per feature; invalid values are null) and per-feature statistics over the valid values. |
| `quanta.features.relative_volume` | Relative Volume | V_t / mean(V_{t-w..t-1}): the current volume over the average of the previous window (the current candle is not in its own average). |
| `quanta.features.rolling_sequence` | Rolling Sequence Builder | Streaming counterpart: keeps the last ``context_length`` feature rows of every instrument and outputs the current window as an array [1, L, F] once it is full and valid. |
| `quanta.features.rolling_std` | Rolling Standard Deviation | Square root of the Rolling Variance. |
| `quanta.features.rolling_variance` | Rolling Variance | Variance of the last w values (ddof 1 by default), trailing window. |
| `quanta.features.select` | Feature Select | Keeps (``names``, in the order given) or drops (``exclude``) features. |
| `quanta.features.sequence_preview` | Sequence Preview | Shows a sample set: shape, features, horizons, counts, ranges and the first samples (observation time, instrument, target time and targets per horizon). |
| `quanta.features.sequence_validation` | Sequence Validation | Checks a sample set: shape, NaN inside values marked valid, windows crossing instruments / gaps / sessions, chronology inside windows, target resolution after observation, and (with ``train`` / ``val`` / ``test`` connected) the pa |
| `quanta.features.sequences` | Historical Sequence Builder | Windows of ``context_length`` consecutive feature rows ending at every ``stride``-th candle, per instrument. |
| `quanta.features.simple_return` | Simple Return | r_t = C_t / C_{t-lag} - 1 within an instrument segment. |
| `quanta.features.sma` | Simple Moving Average | Mean of the last w values including the current one (trailing, never centered). |
| `quanta.features.split` | Chronological Dataset Split | Splits by time only (never at random): train before ``val`` before ``test``, cut at shared timestamps across all instruments. |
| `quanta.features.stack` | Feature Stack | Joins feature series column-wise, in port order a, b, c, ... |
| `quanta.features.targets` | Prediction Target Builder | Adds targets to a sample set. |
| `quanta.features.upper_wick` | Upper Wick | ln(H / max(O,C)) or its fraction of the range. |
| `quanta.features.validation` | Feature Validation | Checks a feature series: no infinite or NaN values where a value is marked valid, NaN where it is not, enough valid values per feature (``min_valid_fraction``), no constant features (warning), and optionally a bound on absolute va |
| `quanta.features.vol_normalization` | Volatility Normalization | z_t = r_t / max(sigma_{t-1}, epsilon) with sigma_{t-1} the volatility BEFORE r_t is observed, so the scale never contains the return it divides. |

## quanta.files

Read, write and append text and binary files, file information, directory listing and creation, copy, move, delete, path join/split and a polling file watcher. Standard library only.

Version 0.1.0; folder `extensions/quanta-files/`; [README](../extensions/quanta-files/README.md).

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.files.read_text` | Read Text File | Reads a whole text file. |
| `quanta.files.write_text` | Write Text File | Writes text to a file, replacing its content (see ``if_exists``). |
| `quanta.files.append_text` | Append Text File | Appends text to a file, creating it when missing. |
| `quanta.files.read_binary` | Read Binary File | Reads a whole file as bytes. |
| `quanta.files.write_binary` | Write Binary File | Writes bytes to a file, replacing its content (see ``if_exists``). |
| `quanta.files.append_binary` | Append Binary File | Appends bytes to a file, creating it when missing. |
| `quanta.files.exists` | File Exists | Whether something exists at the path, and what it is. |
| `quanta.files.info` | File Information | Size, timestamps (seconds since the epoch) and name parts of an existing file or folder. |
| `quanta.files.list_directory` | Directory List | Lists the entries of a folder, matched by a glob pattern on the entry name. |
| `quanta.files.create_directory` | Directory Create | Creates a folder (and, optionally, missing parents). |
| `quanta.files.copy` | File Copy | Copies a file (with its timestamps) or, recursively, a folder. |
| `quanta.files.move` | File Move | Moves or renames a file or folder. |
| `quanta.files.delete` | File Delete | Deletes a file, or a folder when ``recursive`` is on (an empty folder otherwise). |
| `quanta.files.path_join` | Path Join | Joins ``parts`` (a list) or ``a`` and ``b``. |
| `quanta.files.path_split` | Path Split | Splits a path into its parent folder, name, stem, suffix and parts. |
| `quanta.files.watch` | File Watch | Emits an event for every file created, modified or deleted under the path (or for the file itself). |

## quanta.http

Asynchronous HTTP/HTTPS requests with a pooled client per node instance. No retries or polling: build those as workflows.

Version 0.1.0; folder `extensions/quanta-http/`.

- Python dependencies: `httpx>=0.27,<1`
- Custom types: `quanta.http.json`
- Tested: Automated against a local test server (tests/http_server.py).

| Node | Name | Summary |
|---|---|---|
| `quanta.http.request` | HTTP Request | Sends one HTTP/HTTPS request per activation (explicit: connect @exec, or set the node's timing.auto). |

## quanta.logic

Boolean operations, comparisons, data selection (select, switch, multiplexer) and event routing (gate, router, AND, OR, counter, debounce). Standard library only.

Version 0.1.0; folder `extensions/quanta-logic/`.

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.logic.bool_constant` | Boolean | Publishes a configured boolean. |
| `quanta.logic.and` | AND | True when both a and b are true. |
| `quanta.logic.or` | OR | True when a or b (or both) is true. |
| `quanta.logic.xor` | XOR | True when exactly one of a and b is true. |
| `quanta.logic.not` | NOT | Logical negation. |
| `quanta.logic.equal` | Equal | a == b (Python equality; see tolerance). |
| `quanta.logic.not_equal` | Not Equal | a != b (see tolerance). |
| `quanta.logic.greater` | Greater Than | a > b. |
| `quanta.logic.less` | Less Than | a < b. |
| `quanta.logic.greater_equal` | Greater or Equal | a >= b. |
| `quanta.logic.less_equal` | Less or Equal | a <= b. |
| `quanta.logic.select` | Conditional Select | Publishes ``if_true`` or ``if_false`` depending on ``condition``. |
| `quanta.logic.switch` | Data Switch | Routes ``value`` to the ``true`` or the ``false`` output; the other output is not published, so only the chosen branch runs downstream. |
| `quanta.logic.mux` | Multiplexer | Publishes the input selected by ``index`` (0-based). |
| `quanta.logic.demux` | Demultiplexer | Publishes ``value`` on the output selected by ``index`` (0-based) only. |
| `quanta.logic.gate` | Conditional Event Gate | Conditional Event Gate: forwards ``in`` events to ``out`` while the condition is true. Alias: `quanta.timing.gate`. |
| `quanta.logic.router` | Event Router | Event Router: fires the arriving event on the output selected by ``route`` (0-based; data input or parameter). |
| `quanta.logic.event_and` | Event AND | Fires ``out`` once every event input has received an event since the last firing (a barrier). Alias: `quanta.timing.barrier`. |
| `quanta.logic.event_or` | Event OR | Fires ``out`` for every event on any input, with the same payload. |
| `quanta.logic.event_counter` | Event Counter | Counts ``in`` events and publishes the count; ``reset`` sets it to 0. Alias: `quanta.timing.event_counter`. |
| `quanta.logic.debounce` | Event Debounce | Suppresses bursts of events. |

## quanta.marketdata

Candle and candle-series types, schema adaptation of vendor OHLCV columns, validation, duplicate and gap detection, filters, aggregation, Parquet / CSV / Hugging Face sources and historical replay that emits the same Candle objects a live feed would.

Version 0.1.0; folder `extensions/quanta-market-data/`; [README](../extensions/quanta-market-data/README.md).

- Python dependencies: `pyarrow>=14`, `numpy>=1.24`, `huggingface_hub>=0.24`
- Requires extensions: `quanta.parquet`
- Custom types: `quanta.marketdata.candle`, `quanta.marketdata.candles`, `quanta.marketdata.series`
- Tested: Automated on synthetic fixtures and a fake Hub (tests/test_market_data_extension.py). No real dataset or network access is exercised.

| Node | Name | Summary |
|---|---|---|
| `quanta.marketdata.aggregator` | Candle Interval Aggregator | Combines candles into a coarser interval, per instrument: open = first, high = max, low = min, close = last, volume = sum (trade count = sum). |
| `quanta.marketdata.batch_constructor` | Candle Batch Constructor | A candle batch from columns (lists or NumPy arrays; ``symbol`` may be one string) or from a list of Candles. |
| `quanta.marketdata.batch_unpack` | Candle Batch Unpack | A candle batch as NumPy arrays, one per column. |
| `quanta.marketdata.candle_constructor` | Candle Constructor | One Candle from its fields. |
| `quanta.marketdata.candle_unpack` | Candle Unpack | The fields of a Candle, plus ``ohlc``: a dictionary with ``time`` (epoch seconds, interval start) that Candlestick Plot and other generic nodes understand, and ``end`` (interval end, when the interval is known). |
| `quanta.marketdata.csv_source` | Candle CSV Source | Reads candles from a local CSV file (header required). |
| `quanta.marketdata.date_range_filter` | Candle Date Range Filter | Keeps candles whose interval START is in ``[start, end)`` (UTC; text without a zone is read in ``naive_timezone``). |
| `quanta.marketdata.duplicate_detector` | Candle Duplicate Detector | Finds rows that share an instrument key and a timestamp. |
| `quanta.marketdata.hf_inspect` | Hugging Face Dataset Inspect | Describes a Hugging Face dataset WITHOUT downloading data: the pinned commit SHA, license, gating, the Parquet files with their sizes, the configs and splits found in the file layout, and (``read_schema``) the column names and typ |
| `quanta.marketdata.hf_source` | Hugging Face Candle Source | Reads candles from a Hugging Face dataset stored as Parquet. |
| `quanta.marketdata.missing_detector` | Missing Candle Detector | Finds the candles that are not there, per instrument, and separates gaps from market closures. |
| `quanta.marketdata.parquet_source` | Candle Parquet Source | Reads candles from a local Parquet file, a directory of files or a Hive-partitioned dataset. |
| `quanta.marketdata.player` | Candle Batch Player | Plays a candle batch one candle per ``next`` event (for example a clock's tick): the same Candle values a live feed would deliver, but driven by the workflow, so a validated and filtered batch can be replayed. |
| `quanta.marketdata.preview` | Candle Preview | Shows the first rows of a candle batch and a summary (range, instruments, timestamp meaning) in the editor; outputs the same as text. |
| `quanta.marketdata.replay` | Historical Market Replay | Historical Market Replay: reads candles (local Parquet or CSV, with the source parameters) and emits them one at a time as Candle values, in time order, with the candle's own time as the virtual time. |
| `quanta.marketdata.schema_adapter` | Candle Schema Adapter | Turns any Arrow table (from Parquet, CSV, Hugging Face, records ...) into the canonical candle batch. |
| `quanta.marketdata.series` | Candle Series | The candles of one instrument as a Candle Series. |
| `quanta.marketdata.series_unpack` | Candle Series Unpack | The candle batch, key, interval and range of a Candle Series. |
| `quanta.marketdata.sort` | Candle Sort | Stable sort by instrument key then timestamp (``instrument_time``, what series and features need) or by timestamp then instrument key (``time_instrument``, the order of a multi-instrument feed). |
| `quanta.marketdata.statistics` | Candle Statistics | Descriptive statistics per instrument and overall: candle count, first and last timestamp (interval start), lowest low, highest high, total volume, zero-volume candles, median step between candles, null counts. |
| `quanta.marketdata.stream` | Candle Stream | Stream guard: takes Candle values from any source, historical or live, and passes on only those that keep the stream valid: per instrument, timestamps must be strictly increasing (older or repeated candles are rejected with a reas |
| `quanta.marketdata.symbol_filter` | Candle Symbol Filter | Keeps the rows of the listed symbols (or instrument ids, ``field``). |
| `quanta.marketdata.validator` | Candle Validator | Data quality checks for a candle batch. |

## quanta.math

Arithmetic, functions, trigonometry (radians), statistics and constants. Generic over int and float; standard library only.

Version 0.1.0; folder `extensions/quanta-math/`.

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.math.int_constant` | Integer | Publishes a configured integer. |
| `quanta.math.float_constant` | Float | Publishes a configured float. Alias: `quanta.demo.constant`. |
| `quanta.math.constant` | Math Constant | A mathematical constant: pi, e, tau (2 pi), sqrt(2), ln 2, ln 10 or the golden ratio phi. |
| `quanta.math.add` | Add | a + b. Alias: `quanta.demo.add`. |
| `quanta.math.subtract` | Subtract | a - b. |
| `quanta.math.multiply` | Multiply | a * b. Alias: `quanta.demo.multiply`. |
| `quanta.math.divide` | Divide | a / b (always a float). |
| `quanta.math.floor_divide` | Floor Divide | a // b, rounded toward negative infinity. |
| `quanta.math.modulo` | Modulo | a mod b, with the sign of b (Python's %). |
| `quanta.math.power` | Power | a ** b. |
| `quanta.math.min` | Minimum | The smaller of a and b. |
| `quanta.math.max` | Maximum | The larger of a and b. |
| `quanta.math.abs` | Absolute Value | \|value\|. |
| `quanta.math.negate` | Negate | -value. |
| `quanta.math.clamp` | Clamp | Limits value to [low, high]. |
| `quanta.math.lerp` | Linear Interpolation | Linear interpolation a + (b - a) * t. |
| `quanta.math.map_range` | Map Range | Maps value from [in_low, in_high] onto [out_low, out_high] linearly, optionally clamped. |
| `quanta.math.round` | Round | Rounds to ``digits`` decimal places (half to even, like Python's round). |
| `quanta.math.floor` | Floor | Largest integer <= value. |
| `quanta.math.ceil` | Ceiling | Smallest integer >= value. |
| `quanta.math.to_int` | To Integer | Drops the fractional part (toward zero). |
| `quanta.math.to_float` | To Float | Explicit conversion of a number to a float. Alias: `quanta.demo.to_float`. |
| `quanta.math.sqrt` | Square Root | Square root (value >= 0). |
| `quanta.math.exp` | Exponential | e ** value. |
| `quanta.math.ln` | Natural Logarithm | ln(value), value > 0. |
| `quanta.math.log10` | Base-10 Logarithm | log10(value), value > 0. |
| `quanta.math.sin` | Sine | sin(value), value in radians. |
| `quanta.math.cos` | Cosine | cos(value), value in radians. |
| `quanta.math.tan` | Tangent | tan(value), value in radians. |
| `quanta.math.asin` | Arcsine | asin(value) in radians, value in [-1, 1]. |
| `quanta.math.acos` | Arccosine | acos(value) in radians, value in [-1, 1]. |
| `quanta.math.atan` | Arctangent | atan(value) in radians. |
| `quanta.math.radians` | Degrees to Radians | Converts degrees to radians. |
| `quanta.math.degrees` | Radians to Degrees | Converts radians to degrees. |
| `quanta.math.atan2` | Atan2 | atan2(y, x): the angle of the point (x, y) in radians, in (-pi, pi]. |
| `quanta.math.mean` | Mean | Arithmetic mean. |
| `quanta.math.median` | Median | Middle value (mean of the two middle values for even n). |
| `quanta.math.variance` | Variance | Variance (sample or population). |
| `quanta.math.stdev` | Standard Deviation | Standard deviation (sample or population). |
| `quanta.math.sum` | Sum | Sum of the values (0 for an empty list); integers stay integers. |
| `quanta.math.product` | Product | Product of the values (1 for an empty list). |

## quanta.network

Persistent networking: TCP client and server, UDP, WebSocket client and server, an HTTP listener with per-request response contexts, and MQTT. Servers bind to localhost unless configured otherwise. TCP and UDP need only the standard library; WebSockets, HTTP and MQTT import their libraries when used.

Version 0.1.0; folder `extensions/quanta-network/`; [README](../extensions/quanta-network/README.md).

- Python dependencies: `websockets>=13`, `h11>=0.14`, `paho-mqtt>=2.0`
- Custom types: `quanta.network.http_request`, `quanta.network.http_server`, `quanta.network.mqtt_client`, `quanta.network.tcp_connection`, `quanta.network.tcp_server`, `quanta.network.udp_socket`, `quanta.network.websocket`, `quanta.network.websocket_server`
- Tested: Automated over loopback (TCP, UDP, WebSocket, HTTP listener) and MQTT with a fake paho client (no broker). A real MQTT broker, remote hosts and TLS with real certificates: manual only.

| Node | Name | Summary |
|---|---|---|
| `quanta.network.tcp_connect` | TCP Connect | Connects to a TCP server. |
| `quanta.network.tcp_listen` | TCP Listen | Listens for TCP clients (a streaming node). |
| `quanta.network.tcp_receive` | TCP Receive Stream | Receives continuously from each connection it is given (a streaming node) and emits one message per ``framing`` unit, together with the connection it came from. |
| `quanta.network.tcp_read` | TCP Read | Reads one message and returns it (request/response style). |
| `quanta.network.tcp_send` | TCP Send | Sends bytes, text, a list of byte values, or JSON (dict/list). |
| `quanta.network.tcp_close` | TCP Close | Closes a connection or a server now. |
| `quanta.network.udp_open` | UDP Open | Binds a UDP socket. |
| `quanta.network.udp_send` | UDP Send | Sends one datagram (bytes, text, byte list or JSON) to ``host:port``, or to the socket's default destination when they are empty. |
| `quanta.network.udp_receive` | UDP Receive Stream | Emits every received datagram with its sender (a streaming node). |
| `quanta.network.udp_close` | UDP Close | Closes the socket now (owned sockets also close when the run ends). |
| `quanta.network.websocket_connect` | WebSocket Connect | Connects to a ws:// or wss:// URL. |
| `quanta.network.websocket_listen` | WebSocket Listen | A WebSocket server (a streaming node). |
| `quanta.network.websocket_receive` | WebSocket Receive Stream | Emits every message of each connection it is given (a streaming node). |
| `quanta.network.websocket_send` | WebSocket Send | Sends one message: bytes go as a binary message, everything else as text (dict and list as JSON). |
| `quanta.network.websocket_close` | WebSocket Close | Closes a connection (with a close code and reason) or a server. |
| `quanta.network.http_listener` | HTTP Listener | Serves HTTP (a streaming node). |
| `quanta.network.http_response` | HTTP Response | Answers the request it is given. |
| `quanta.network.mqtt_connect` | MQTT Connect | Connects to an MQTT broker and stays connected (paho reconnects automatically). |
| `quanta.network.mqtt_publish` | MQTT Publish | Publishes one message. |
| `quanta.network.mqtt_receive` | MQTT Receive Stream | Subscribes to ``topic`` (wildcards + and # allowed) and emits each message (a streaming node). |
| `quanta.network.mqtt_disconnect` | MQTT Disconnect | Disconnects now (owned clients also disconnect when the run ends). |

## quanta.numpy

NumPy arrays as a native value type: construction (array, zeros, ones, arange, linspace), shape (reshape, flatten, transpose, concatenate, stack, slice, broadcast, cast), elementwise arithmetic with broadcasting, matrix multiplication, dot, norm, reductions (mean, standard deviation, min, max, sum), FFTs and spectra (magnitude, phase, frequency bins, windows) and conversions to lists and bytes. Arrays pass between nodes by reference, never serialized.

Version 0.1.0; folder `extensions/quanta-numpy/`; [README](../extensions/quanta-numpy/README.md).

- Python dependencies: `numpy>=1.24`
- Custom types: `quanta.numpy.ndarray`
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.numpy.array` | Array | Builds an array from the ``values`` input (a list, nested lists, a number or an array) or, when it is not connected, from the ``values`` parameter. |
| `quanta.numpy.zeros` | Zeros | An array of zeros with the given shape and dtype. |
| `quanta.numpy.ones` | Ones | An array of ones with the given shape and dtype. |
| `quanta.numpy.full` | Full | An array filled with ``fill_value``. |
| `quanta.numpy.arange` | Arange | Evenly spaced values in the half-open interval [start, stop) with the given step. |
| `quanta.numpy.linspace` | Linspace | ``num`` evenly spaced values from start to stop (stop included unless ``endpoint`` is off). |
| `quanta.numpy.copy` | Copy Array | An independent, writable copy (C order). |
| `quanta.numpy.reshape` | Reshape | A new shape with the same number of elements; one dimension may be -1 (inferred). |
| `quanta.numpy.flatten` | Flatten | A 1-D array of all elements (a view when possible). |
| `quanta.numpy.transpose` | Transpose | Permutes the axes: reversed by default, or in the order given by ``axes``. |
| `quanta.numpy.concatenate` | Concatenate | Joins arrays along an existing axis: the ``arrays`` list, then ``a``, ``b`` and ``c``. |
| `quanta.numpy.stack` | Stack | Joins same-shaped arrays along a new axis: the ``arrays`` list, then ``a``, ``b`` and ``c``. |
| `quanta.numpy.slice` | Slice | Basic indexing with NumPy syntax, e.g. |
| `quanta.numpy.broadcast_to` | Broadcast To | A read-only view of the array broadcast to ``shape`` (NumPy broadcasting rules). |
| `quanta.numpy.astype` | Cast | Converts to another dtype. |
| `quanta.numpy.info` | Array Information | Shape, dtype, number of dimensions, element count and size in bytes. |
| `quanta.numpy.add` | Array Add | a + b, element by element. |
| `quanta.numpy.subtract` | Array Subtract | a - b, element by element. |
| `quanta.numpy.multiply` | Array Multiply | a * b, element by element. |
| `quanta.numpy.divide` | Array Divide | a / b (true division), element by element; division by zero gives inf or nan unless errors is raise. |
| `quanta.numpy.power` | Array Power | a ** b, element by element. |
| `quanta.numpy.binary` | Elementwise Binary | Any elementwise operation of two arrays with broadcasting: arithmetic, maximum/minimum, arctan2, hypot, comparisons (boolean result) and logical operations. |
| `quanta.numpy.function` | Elementwise Function | Applies a function to every element: abs, sqrt, exp, log, trigonometry (radians), rounding, sign, reciprocal, conjugate, real and imaginary parts, tests and angle conversions. |
| `quanta.numpy.clip` | Clip | Limits every element to [minimum, maximum]. |
| `quanta.numpy.matmul` | Matrix Multiply | Matrix product ``a @ b``. |
| `quanta.numpy.dot` | Dot Product | ``numpy.dot``: the inner product of vectors, the matrix product of 2-D arrays, a sum product over the last axis of ``a`` and the second-to-last of ``b`` otherwise. |
| `quanta.numpy.norm` | Norm | Vector or matrix norm (``numpy.linalg.norm``). |
| `quanta.numpy.mean` | Array Mean | Arithmetic mean. |
| `quanta.numpy.std` | Array Standard Deviation | Standard deviation (population by default; ddof 1 for the sample estimate). |
| `quanta.numpy.min` | Array Minimum | Smallest element. |
| `quanta.numpy.max` | Array Maximum | Largest element. |
| `quanta.numpy.sum` | Array Sum | Sum of the elements (0 for an empty array). |
| `quanta.numpy.fft` | FFT | Discrete Fourier transform along ``axis`` (complex result). |
| `quanta.numpy.ifft` | Inverse FFT | Inverse discrete Fourier transform (complex result). |
| `quanta.numpy.rfft` | Real FFT | Fourier transform of a real signal: the n // 2 + 1 non-negative frequency bins. |
| `quanta.numpy.irfft` | Inverse Real FFT | Real signal from Real FFT bins. |
| `quanta.numpy.fftfreq` | FFT Frequencies | The frequency of every bin of an FFT of length ``n`` at ``sample_rate`` (Hz when the rate is in Hz). |
| `quanta.numpy.fftshift` | FFT Shift | Moves the zero-frequency bin to the centre (``inverse`` undoes it). |
| `quanta.numpy.magnitude` | Magnitude | Absolute value of (complex) spectrum bins. |
| `quanta.numpy.phase` | Phase | Angle of complex values (``numpy.angle``), in radians or degrees, optionally unwrapped along the last axis to remove 2*pi jumps. |
| `quanta.numpy.window` | Window | Multiplies the last axis by a window function to reduce spectral leakage before an FFT. |
| `quanta.numpy.to_list` | Array to List | Nested Python lists of Python numbers (``tolist``). |
| `quanta.numpy.from_bytes` | Bytes to Array | Interprets bytes as an array of ``dtype`` without copying (``numpy.frombuffer``): a read-only view of the bytes. |
| `quanta.numpy.to_bytes` | Array to Bytes | The raw element bytes (C order) in the chosen byte order; ``dtype`` converts first. |

## quanta.parquet

Parquet files and datasets as Arrow tables: schema and metadata inspection, reads with column selection, row filters and limits, streaming of row groups, partitioned datasets, writes and conversion. Memory limits are explicit.

Version 0.1.0; folder `extensions/quanta-parquet/`; [README](../extensions/quanta-parquet/README.md).

- Python dependencies: `pyarrow`, `numpy`
- Requires extensions: none
- Custom types: `quanta.parquet.batch`, `quanta.parquet.schema`, `quanta.parquet.table`
- Tested: Automated (tests/test_parquet_extension.py).

| Node | Name | Summary |
|---|---|---|
| `quanta.parquet.concatenate` | Table Concatenate | Stacks tables with the same columns end to end. |
| `quanta.parquet.filter` | Table Filter | Keeps the rows where the expression is true (null counts as false). |
| `quanta.parquet.from_numpy` | NumPy to Table | Builds a table from a NumPy array or a dictionary of arrays. |
| `quanta.parquet.from_records` | Records to Table | Builds a table from a list of dictionaries (rows) or a dictionary of lists (columns). |
| `quanta.parquet.info` | Parquet File Information | Describes a Parquet file, a folder of files or a glob pattern from the file footers only: no data is read. |
| `quanta.parquet.preview` | Table Preview | Shows the first ``rows`` rows of a table or batch in the editor and outputs them as text and as Python records; the table itself is not modified or copied. |
| `quanta.parquet.read` | Parquet Reader | Reads one Parquet file (or a glob pattern of files) into an Arrow table. |
| `quanta.parquet.read_batches` | Parquet Batch Reader | Streams a Parquet file, folder (partitioned or not) or glob pattern as record batches, one row group at a time, so the dataset can be far larger than memory. |
| `quanta.parquet.read_dataset` | Parquet Dataset Reader | Reads a folder of Parquet files, recursively, as one Arrow table: the files may be partitioned in Hive style (``symbol=AAPL/year=2024/part-0.parquet``) or by plain folder levels (``partitioning = directory`` with ``partition_colum |
| `quanta.parquet.rename` | Table Column Rename | Renames columns from a mapping ``{"old": "new"}`` (parameter or input). |
| `quanta.parquet.schema` | Table Schema | The schema of a table, record batch or schema: the ``schema`` object, column ``names``, a ``types`` dictionary of readable type names and per-column ``info`` (nullable, key-value metadata). |
| `quanta.parquet.select` | Table Column Select | Keeps (or, with ``mode = drop``, removes) the listed columns, in the listed order. |
| `quanta.parquet.slice` | Table Slice | Rows ``offset`` to ``offset + length`` (``length`` 0 = to the end; a negative offset counts from the end). |
| `quanta.parquet.sort` | Table Sort | Stable sort by the listed keys: ``"symbol, timestamp desc"`` (ascending unless ``desc``). |
| `quanta.parquet.to_numpy` | Table to NumPy | Columns of a table as NumPy arrays. |
| `quanta.parquet.to_records` | Table to Records | Python records: a list of dictionaries, one per row (``orient = rows``), or a dictionary of lists (``columns``). |
| `quanta.parquet.write` | Parquet Writer | Writes Arrow tables or record batches to Parquet. |

## quanta.process

One-shot commands and persistent subprocesses with streamed stdout/stderr, stdin writes, status, wait and stop, plus environment variables. Direct argv invocation by default; shell mode is opt-in. Standard library only.

Version 0.1.0; folder `extensions/quanta-process/`; [README](../extensions/quanta-process/README.md).

- Python dependencies: none
- Custom types: `quanta.process.handle`
- Tested: Automated with Python subprocess fixtures on Windows. POSIX shells: covered by the same tests but not run on Linux or macOS in this milestone.

| Node | Name | Summary |
|---|---|---|
| `quanta.process.execute` | Execute Command | Runs a program to completion and publishes its output, exit code and duration. |
| `quanta.process.start` | Start Process | Starts a persistent subprocess and publishes its handle. |
| `quanta.process.write` | Process Input | Writes a string or bytes to the process's stdin. |
| `quanta.process.stdout` | Process Output | Streams the process's stdout: one emission per line, or per chunk as read. |
| `quanta.process.stderr` | Process Error | Streams the process's stderr, like Process Output. |
| `quanta.process.status` | Process Status | Whether the process is running, its pid, and its exit code (-1 while running). |
| `quanta.process.wait` | Wait for Process | Waits until the process exits and publishes its exit code. |
| `quanta.process.stop` | Stop Process | Stops the process: terminate (kill after ``timeout``) or kill. |
| `quanta.process.env` | Environment Variable | Reads an environment variable of the QUANTA process. |

## quanta.recording

Data recording and replay: Recorder (any number of channels, timestamps, chunked JSON Lines storage with optional gzip, explicit start, stop and flush, record, byte and dropped counts), Replay (original timing, faster or slower playback, as fast as possible, single steps, external clock control, seeking, looping; deterministic virtual time), Recording Info, Recording Seek (random access by position) and Recording Export (CSV, JSON Lines, JSON). Values are stored through registered type serializers; nothing is pickled, so recordings from untrusted sources are safe to load.

Version 0.1.0; folder `extensions/quanta-recording/`; [README](../extensions/quanta-recording/README.md).

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.recording.recorder` | Recorder | Records every new value on its inputs, one channel per input, with its timestamp: the value's own time (virtual time in deterministic runs) or, with ``time = wall``, the wall clock when it arrived. |
| `quanta.recording.replay` | Replay | Plays a recording back. |
| `quanta.recording.info` | Recording Info | What a recording holds: channels with their types and record counts, duration, number of records, bytes, dropped and unserializable counts, status (``recording`` means it was not closed; chunks the manifest does not list yet are still found and counted). |
| `quanta.recording.seek` | Recording Seek | Random access: the value of every channel at ``position`` (seconds since the recording's first record): the latest record at or before it (``match = previous``) or the closest one (``nearest``). |
| `quanta.recording.export` | Recording Export | Exports a recording (or a time range and some channels of it) for other tools: ``csv`` (columns time, position, channel, sequence, value; non-scalar values as JSON), ``jsonl`` (one object per record) or ``json`` (one array). |

## quanta.serial

Serial ports through a persistent connection handle: list ports, open and configure (baud, framing, flow control, timeouts), read bytes or lines, a streaming receiver (chunks, delimited or fixed frames), write, flush, status and close. Includes simulated devices (sim://) for testing without hardware.

Version 0.1.0; folder `extensions/quanta-serial/`; [README](../extensions/quanta-serial/README.md).

- Python dependencies: `pyserial>=3.5`
- Custom types: `quanta.serial.connection`
- Tested: Automated with simulated ports (sim://echo, telemetry, lines) and pyserial loop://. Real ports: manual only.

| Node | Name | Summary |
|---|---|---|
| `quanta.serial.list_ports` | List Serial Ports | Lists the serial ports the operating system reports, with USB identifiers when known. |
| `quanta.serial.open` | Serial Open | Opens a serial port and keeps it open for the run. |
| `quanta.serial.configure` | Serial Configure | Changes the settings of an open port. |
| `quanta.serial.read` | Serial Read | Reads ``size`` bytes, waiting up to ``timeout`` (or the port's read timeout when ``timeout`` is -2). |
| `quanta.serial.read_line` | Serial Read Line | Reads up to and including ``delimiter`` (escapes such as \n, \r\n, \x00 work) or ``max_size`` bytes, waiting up to the timeout. |
| `quanta.serial.receive` | Serial Receive Stream | Receives continuously in the background and emits as data arrives (a streaming node). |
| `quanta.serial.write` | Serial Write | Writes bytes, a string (encoded) or a list of byte values. |
| `quanta.serial.flush` | Serial Flush | ``output`` waits until written data is sent; ``discard_input`` and ``discard_output`` drop buffered bytes. |
| `quanta.serial.status` | Serial Status | Whether the connection is open, buffered byte counts, settings and modem lines. |
| `quanta.serial.close` | Serial Close | Closes the port now. |

## quanta.serialization

JSON, CSV and MessagePack encoding and decoding of plain data (no arbitrary-object deserialization).

Version 0.1.0; folder `extensions/quanta-serialization/`.

- Python dependencies: `msgpack>=1.0,<2`
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.serialization.json_parse` | JSON Parse | Parses JSON text (a string, or UTF-8 bytes) into plain values. |
| `quanta.serialization.json_serialize` | JSON Serialize | Serializes a plain value to JSON text. |
| `quanta.serialization.csv_parse` | CSV Parse | Parses CSV text into rows. |
| `quanta.serialization.csv_serialize` | CSV Serialize | Writes rows as CSV text. |
| `quanta.serialization.msgpack_encode` | MessagePack Encode | Encodes a plain value as MessagePack bytes (strings as str, bytes as bin). |
| `quanta.serialization.msgpack_decode` | MessagePack Decode | Decodes MessagePack bytes into plain values. |

## quanta.sqlite

SQLite databases through a shared connection handle: open, execute (with parameters or as a script), query to rows, insert, update, delete, and explicit transactions. Standard library only.

Version 0.1.0; folder `extensions/quanta-sqlite/`; [README](../extensions/quanta-sqlite/README.md).

- Python dependencies: none
- Custom types: `quanta.sqlite.connection`
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.sqlite.open` | Open Database | Opens (or creates) a database file, or ``:memory:``. |
| `quanta.sqlite.close` | Close Database | Closes the connection now (rolling back an open transaction). |
| `quanta.sqlite.execute` | Execute SQL | Runs one statement with optional parameters (a list for ``?`` placeholders, a dict for ``:name``), or, with ``script`` on, several statements separated by semicolons (no parameters). |
| `quanta.sqlite.query` | Query | Runs a SELECT (or any statement returning rows) and outputs the rows as a list of dicts keyed by column name. |
| `quanta.sqlite.insert` | Insert Rows | Inserts one row (a dict) or many (a list of dicts with the same keys). |
| `quanta.sqlite.update` | Update Rows | Sets columns from ``values`` on the rows matching ``where`` (SQL with ``?`` placeholders bound from ``where_parameters``). |
| `quanta.sqlite.delete` | Delete Rows | Deletes the rows matching ``where``. |
| `quanta.sqlite.begin` | Begin Transaction | Starts a transaction. |
| `quanta.sqlite.commit` | Commit | Commits the open transaction. |
| `quanta.sqlite.rollback` | Rollback | Discards the open transaction. |

## quanta.state

Per-instance memory: registers, sample and hold, delays, counters, accumulators, queues, buffers, rate limiting and change, threshold and edge detection. Standard library only.

Version 0.1.0; folder `extensions/quanta-state/`.

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.state.register` | Register | Stores the latched ``value`` when ``write`` fires and publishes it. |
| `quanta.state.sample_hold` | Sample and Hold | Sample and Hold: each ``@exec`` (or ``sample`` event) publishes the input's current value; between samples the output keeps the last one. Alias: `quanta.timing.sample`. |
| `quanta.state.previous` | Previous Value | Previous Value: on each new input, publishes the input before it. |
| `quanta.state.delay` | Delay | Clocked unit delay. Alias: `quanta.demo.delay`. |
| `quanta.state.counter` | Counter | Publishes start, start + step, ... Alias: `quanta.demo.counter`. |
| `quanta.state.accumulator` | Accumulator (Resettable) | Running sum of the input values, published after each one. |
| `quanta.state.fifo` | FIFO Queue | First in, first out. |
| `quanta.state.lifo` | LIFO Stack | Last in, first out. |
| `quanta.state.rolling_buffer` | Rolling (Ring) Buffer | Rolling (ring) buffer: keeps the last ``capacity`` values, oldest first. |
| `quanta.state.batch` | Batch Collector | Collects values into batches of ``size`` and publishes each full batch as a list, then starts an empty one (batches never overlap; nothing is dropped). |
| `quanta.state.rate_limiter` | Rate Limiter | Passes at most one value per ``interval`` seconds; values arriving sooner are dropped and counted as ``dropped``. |
| `quanta.state.change_detector` | Change Detector | Fires ``changed`` (payload: the new value) and publishes the value when it differs from the last published one. |
| `quanta.state.threshold` | Threshold Detector | Compares a number with ``threshold`` using hysteresis: the state becomes high above threshold + hysteresis and low below threshold - hysteresis, so noise near the threshold does not chatter. |
| `quanta.state.edge` | Edge Detector (Rising/Falling) | Rising and falling edge detector for a boolean: fires ``rising`` on false -> true and ``falling`` on true -> false. |

## quanta.string

Text processing nodes (format, split, join, search, regular expressions, encodings, URL quoting). Standard library only.

Version 0.1.0; folder `extensions/quanta-string/`.

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.string.constant` | String | Publishes the configured string. |
| `quanta.string.concatenate` | Concatenate | Joins 'first', 'second' and, when connected, 'third', in that order, with 'separator' between consecutive parts. |
| `quanta.string.format` | Format | Fills a template such as 'Hello {name}, total {total:.2f}' from the 'values' dictionary using Python str.format rules. |
| `quanta.string.split` | Split | Splits 'text' at each occurrence of 'separator' (Python str.split). |
| `quanta.string.join` | Join | Joins a list of strings with 'separator'. |
| `quanta.string.replace` | Replace | Replaces occurrences of 'old' with 'new', left to right, non-overlapping. |
| `quanta.string.slice` | Slice | Returns text[start:stop:step] with Python slicing rules: negative indices count from the end, out-of-range indices are clipped, and an empty start or stop means the respective end. |
| `quanta.string.length` | Length | Number of Unicode code points in 'text' (Python len). |
| `quanta.string.trim` | Trim | Removes characters from both ends, the start or the end (str.strip/lstrip/rstrip). |
| `quanta.string.uppercase` | Uppercase | Unicode uppercase (str.upper). |
| `quanta.string.lowercase` | Lowercase | Unicode lowercase (str.lower). |
| `quanta.string.title_case` | Title Case | Python str.title: the first letter of every run of letters is uppercased and the rest lowercased, so "they're" becomes "They'Re". |
| `quanta.string.contains` | Contains | True when 'substring' occurs in 'text'. |
| `quanta.string.starts_with` | Starts With | True when 'text' begins with 'prefix'. |
| `quanta.string.ends_with` | Ends With | True when 'text' ends with 'suffix'. |
| `quanta.string.find` | Find | Index of the first (or, with 'from_end', the last) occurrence of 'substring' at or after 'start' (str.find/rfind). |
| `quanta.string.regex_match` | Regex Match | Searches 'text' with a Python regular expression (re.search). |
| `quanta.string.regex_replace` | Regex Replace | re.subn: replaces matches of 'pattern' with 'replacement', which may refer to groups as \1 or \g<name>. |
| `quanta.string.encode` | Encode | str.encode: converts text to bytes with 'encoding' (any Python codec name). |
| `quanta.string.decode` | Decode | bytes.decode: converts bytes to text with 'encoding'. |
| `quanta.string.url_encode` | URL Encode | Percent-encodes text as UTF-8 (urllib.parse.quote). |
| `quanta.string.url_decode` | URL Decode | Decodes %XX escapes as UTF-8 (urllib.parse.unquote, errors='strict' unless 'lenient'). |

## quanta.time

Time utilities: current timestamp (wall or activation time), monotonic time, date and time components, formatting and parsing with time zones, stopwatch (monotonic or virtual time), timer and wall-clock scheduled events. Works with the quanta.timing clocks: Virtual Clock (pause, resume, reset, single steps, explicit advancement, simulation rate), Step Clock (completion-driven) and Accelerated Clock.

Version 0.1.0; folder `extensions/quanta-time/`; [README](../extensions/quanta-time/README.md).

- Python dependencies: none
- Requires extensions: `quanta.timing`
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.time.now` | Current Timestamp | The current wall-clock time (Unix seconds, UTC based) on each activation: at the start of the run, on ``@exec``, or whenever ``trigger`` receives a value. |
| `quanta.time.monotonic` | Monotonic Time | Monotonic clock readings for measuring durations: ``seconds`` never jumps when the wall clock is adjusted (it has no meaning across reboots), ``perf`` is the highest-resolution counter, ``elapsed`` counts from this node's first activation in the run. |
| `quanta.time.datetime` | DateTime | Calendar components of a timestamp in a time zone (year, month, day, hour, minute, second with fraction, weekday 0 = Monday, day of year, ISO week, UTC offset), or, with ``components`` connected, the timestamp of the given components (missing ones default to the start of the period: month 1, day 1, 00:00:00). |
| `quanta.time.format` | DateTime Format | Formats a timestamp as text: ``iso`` (ISO 8601, ``Z`` for UTC), ``unix`` (seconds), ``unix_ms`` or a strftime pattern such as ``%Y-%m-%d %H:%M:%S`` in ``timezone``. |
| `quanta.time.parse` | DateTime Parse | Parses text into a Unix timestamp: ``iso`` (ISO 8601, with ``Z`` or an offset), ``unix``, ``unix_ms`` or a strptime pattern. |
| `quanta.time.stopwatch` | Stopwatch | Measures elapsed time between ``start`` and ``stop``, with ``lap`` splits. |
| `quanta.time.timer` | Timer | Fires ``fired`` ``delay`` seconds after ``start`` (the payload may give another delay). |
| `quanta.time.schedule` | Scheduled Event | Fires at wall-clock times: ``interval`` (every ``interval`` seconds; ``align`` puts the firings on multiples of the interval, e.g. |

## quanta.timing

Clocks and event coordination. Clocks: Virtual Clock (deterministic simulated time with pause, resume, reset, single steps, explicit advancement and a simulation rate), Step Clock (completion-driven advancement), Realtime Clock, Accelerated Clock (fast realtime ticks, optional acknowledgement) and Manual Trigger. Coordination: dividers, barriers, gates, counters. Ordinary extension: uses only the public SDK.

Version 0.1.0; folder `extensions/quanta-timing/`.

- Python dependencies: none
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.timing.virtual_clock` | Virtual Clock | Ticks in virtual (simulated) time, independent of the wall clock. |
| `quanta.timing.realtime_clock` | Realtime Clock | Ticks on the wall clock at ``rate`` Hz. |
| `quanta.timing.manual_trigger` | Manual Trigger | Fires ``fired`` each time it receives an event on @exec, e.g. |
| `quanta.timing.step_clock` | Step Clock | A Virtual Clock that advances only when told to: the first tick is emitted at the start, then one tick per ``step`` event. |
| `quanta.timing.accelerated_clock` | Accelerated Clock | Realtime ticks carrying accelerated virtual timestamps: tick ``index`` has virtual ``time`` ``start + index * interval`` and is emitted after ``index * interval / speed`` wall seconds. |
| `quanta.timing.divider` | Clock Divider | Fires ``out`` on every n-th ``in`` event (a derived clock with its own tick index). |

## quanta.torch

PyTorch infrastructure: tensors, models, optimizers, datasets and data loaders as native value types passed by reference. Hardware-independent device management through a backend registry (CPU first class; CUDA, ROCm, MPS and XPU detected at runtime when the installed PyTorch provides them), capability probing, explicit placement and configurable CPU fallback. Tensor construction and shape operations, datasets with explicit event-driven batch iteration, model forward with gradient modes, generic training primitives (optimizers, losses, backward, clipping, a locked training step), metrics, portable checkpoints loaded with weights_only, seeding and deterministic mode. Task agnostic: no model architectures beyond a small generic MLP for tests and examples.

Version 0.1.0; folder `extensions/quanta-torch/`; [README](../extensions/quanta-torch/README.md). Architecture, hardware support and measurements: [TORCH.md](TORCH.md).

- Python dependencies: `torch`, `numpy>=1.24`
- Custom types: `quanta.torch.tensor`, `quanta.torch.model`, `quanta.torch.optimizer`, `quanta.torch.dataset`, `quanta.torch.dataloader`, `quanta.torch.model_state`, `quanta.torch.metrics`
- Tested: Automated (CPU only; CUDA, ROCm, MPS and XPU not verified, their tests skip without hardware).

| Node | Name | Summary |
|---|---|---|
| `quanta.torch.available_devices` | Available Devices | Every registered backend with its availability, and every usable device. |
| `quanta.torch.device_info` | Device Information | Name, properties and memory of one device. |
| `quanta.torch.device_selector` | Device Selector | Chooses the compute device: ``auto`` takes the first available backend in ``preference`` order, anything else is an explicit request. |
| `quanta.torch.device_memory` | Device Memory Information | Total, free and PyTorch-allocated memory of a device, in bytes (None when the backend does not report it). |
| `quanta.torch.capabilities` | Backend Capability Detection | Probes what a device can do: tensor and matmul support per precision (float32, float64, float16, bfloat16), autocast precisions, TF32 and cuDNN where relevant, channels_last, pinned memory. |
| `quanta.torch.tensor_to_device` | Tensor to Device | Moves (copies) a tensor to a device. |
| `quanta.torch.model_to_device` | Model to Device | Moves a model's parameters and buffers to a device (and optionally casts them) in place, then publishes the same model. |
| `quanta.torch.from_numpy` | NumPy to Tensor | A tensor from a NumPy array. |
| `quanta.torch.to_numpy` | Tensor to NumPy | A NumPy array from a tensor. |
| `quanta.torch.tensor` | Tensor Constructor | A new tensor from nested lists of numbers (``torch.tensor``, always a copy). |
| `quanta.torch.shape` | Tensor Shape | Shape, rank, element count, dtype, device and gradient flag of a tensor. |
| `quanta.torch.reshape` | Reshape | A tensor with a new shape (one dimension may be -1). |
| `quanta.torch.transpose` | Transpose | Swaps two dimensions, or reorders all of them with ``dims`` (a permutation). |
| `quanta.torch.slice` | Slice | Elements ``start:stop:step`` along ``dim`` (Python slice rules; step > 0). |
| `quanta.torch.concatenate` | Concatenate | Joins tensors along an existing dimension (``torch.cat``). |
| `quanta.torch.stack` | Stack | Joins equal-shaped tensors along a new dimension (``torch.stack``). |
| `quanta.torch.cast` | Cast | Converts the element type. |
| `quanta.torch.detach` | Detach | The same data without gradient tracking (``detach``): a view that shares memory; gradients no longer flow back through it. |
| `quanta.torch.clone` | Clone | An independent copy in new memory. |
| `quanta.torch.zeros` | Zeros | A new tensor filled with 0. |
| `quanta.torch.ones` | Ones | A new tensor filled with 1. |
| `quanta.torch.random` | Random Tensor | A random tensor from the node's own seeded generator: every activation draws the next values. |
| `quanta.torch.compare` | Tensor Compare | Compares two tensors: exact equality (same shape, dtype and values), closeness within ``rtol``/``atol`` and the largest absolute difference. |
| `quanta.torch.item` | Tensor to Number | The value of a one-element tensor as a Python number (reads it: waits for the device). |
| `quanta.torch.synthetic_regression` | Synthetic Regression Data | A synthetic linear regression problem for tests and examples: ``inputs`` (samples x features) drawn from a standard normal, ``targets = inputs @ weights + bias + noise``. |
| `quanta.torch.tensor_dataset` | Tensor Dataset | A dataset of rows: sample ``i`` is ``(inputs[i], targets[i])`` (or ``(inputs[i],)``). |
| `quanta.torch.dataloader` | DataLoader | Batching for a dataset. |
| `quanta.torch.dataset_length` | Dataset Length | Number of samples of a map-style dataset. |
| `quanta.torch.dataset_subset` | Dataset Subset | A view of some samples of a dataset, by explicit ``indices`` or by the range ``start:stop:step``. |
| `quanta.torch.dataset_info` | Dataset Information | Class, length and the structure of the first sample (shapes, dtypes and devices). |
| `quanta.torch.batch_iterator` | Batch Iterator | Explicit iteration over a DataLoader: every ``@exec`` event publishes the next batch and fires ``ready``. |
| `quanta.torch.mlp` | Model Builder (MLP) | A generic multilayer perceptron (``nn.Sequential`` of Linear layers and activations) for tests and examples. |
| `quanta.torch.model_info` | Model Information | Class, parameter counts, devices, dtypes, mode, memory and a text summary of a model. |
| `quanta.torch.parameter_info` | Model Parameter Information | One row per parameter: name, shape, dtype, device, requires_grad, element count and, when a gradient exists, its norm. |
| `quanta.torch.forward` | Model Forward | Runs ``model(input)``. |
| `quanta.torch.train_mode` | Model Train Mode | Puts the model in training mode (dropout active, batch norm updates statistics), in place, and publishes it. |
| `quanta.torch.eval_mode` | Model Eval Mode | Puts the model in evaluation mode (dropout off, batch norm uses running statistics), in place, and publishes it. |
| `quanta.torch.adam` | Adam | Adam over the model's trainable parameters. |
| `quanta.torch.adamw` | AdamW | AdamW (decoupled weight decay) over the model's trainable parameters. |
| `quanta.torch.sgd` | SGD | Stochastic gradient descent with optional momentum and Nesterov momentum. |
| `quanta.torch.zero_grad` | Optimizer Zero Grad | Clears the gradients of the optimizer's parameters (``set_to_none`` frees them). |
| `quanta.torch.optimizer_step` | Optimizer Step | Updates the parameters from their gradients (``optimizer.step()``), in place. |
| `quanta.torch.backward` | Backward | Backpropagates a scalar loss (``loss.backward()``): gradients accumulate into every parameter that contributed. |
| `quanta.torch.clip_gradients` | Gradient Clipping | Scales gradients so their total norm is at most ``max_norm`` (``clip_grad_norm_``), or clamps each gradient element to ``[-max_norm, max_norm]`` with ``mode = value``. |
| `quanta.torch.mse_loss` | MSE Loss | Mean squared error between prediction and target (same shapes). |
| `quanta.torch.mae_loss` | MAE Loss | Mean absolute error (L1) between prediction and target (same shapes). |
| `quanta.torch.cross_entropy_loss` | Cross Entropy Loss | Cross entropy of class logits (N, C, ...) against class indices (N, ...) or class probabilities. |
| `quanta.torch.bce_loss` | Binary Cross Entropy Loss | Binary cross entropy against targets in [0, 1]. |
| `quanta.torch.quantile_loss` | Quantile (Pinball) Loss | Pinball (quantile) loss: ``max(q * e, (q - 1) * e)`` with ``e = target - prediction``. |
| `quanta.torch.training_metrics` | Training Metrics | Accumulates training statistics from any loss stream: step count, latest, running mean (over ``window`` steps, 0 = all), minimum and first loss, learning rate, gradient norm, samples and throughput (samples per wall-clock second between the first and latest update). |
| `quanta.torch.lr_info` | Learning Rate Information | The learning rate of every parameter group (and the first one as a number). |
| `quanta.torch.training_step` | Training Step | One generic optimization step: zero_grad, forward, loss, backward, optional gradient clipping, optimizer step. |
| `quanta.torch.model_state` | Model State | The model's state_dict as a Model State. |
| `quanta.torch.model_state_save` | Model State Save | Writes a model's parameters (or a Model State) to a file: CPU tensors, written atomically. |
| `quanta.torch.model_state_load` | Model State Load | Reads a model state file safely (weights_only, onto the CPU) and, when a model is connected, copies it into that model's parameters (on whatever device the model is). |
| `quanta.torch.checkpoint_save` | Checkpoint Save | Saves a training checkpoint: model state, optimizer state (optional), step and epoch, configuration metadata and generator states, all as CPU tensors and plain values, written atomically. |
| `quanta.torch.checkpoint_load` | Checkpoint Load | Loads a checkpoint safely (weights_only, onto the CPU) into a model built separately and, when connected, into an optimizer created for that model. |
| `quanta.torch.seed` | Random Seed | Seeds PyTorch's global generators on the CPU and every available backend, and optionally Python's ``random`` and NumPy's global generator. |
| `quanta.torch.deterministic` | Deterministic Mode | Turns on deterministic algorithms (``torch.use_deterministic_algorithms``) and, where cuDNN exists, ``cudnn.deterministic`` with ``benchmark`` off. |
| `quanta.torch.training_config` | Training Configuration | Training configuration metadata: the ``config`` parameter, the connected device and seed, library versions, platform, available backends and deterministic settings. |

## quanta.usb

Raw USB devices (pyusb with a libusb backend: discover, inspect descriptors, open and claim an interface, bulk/interrupt read and write, control transfers) and HID devices (hidapi: discover, open, read and write reports, feature reports). Both backends are optional; nodes explain what is missing. Never replaces operating-system drivers.

Version 0.1.0; folder `extensions/quanta-usb/`; [README](../extensions/quanta-usb/README.md).

- Python dependencies: none
- Custom types: `quanta.usb.device`, `quanta.usb.hid_device`
- Tested: Automated with simulated pyusb and hidapi backends. Real USB and HID devices (libusb, hidapi drivers): manual only.

| Node | Name | Summary |
|---|---|---|
| `quanta.usb.discover` | USB Discover | Lists connected USB devices matching the filters. |
| `quanta.usb.info` | USB Device Information | Identifiers plus configuration, interface and endpoint descriptors of an open device. |
| `quanta.usb.open` | USB Open | Opens the matching device (``index`` picks among several), selects a configuration and claims ``interface``. |
| `quanta.usb.read` | USB Read | Reads up to ``size`` bytes from an IN endpoint (0 = the interface's first bulk or interrupt IN endpoint). |
| `quanta.usb.write` | USB Write | Writes bytes to an OUT endpoint (0 = the first bulk or interrupt OUT endpoint). |
| `quanta.usb.control` | USB Control Transfer | A control transfer. |
| `quanta.usb.close` | USB Close | Releases the interface and closes the device now (also done when the run ends). |
| `quanta.usb.hid_discover` | HID Discover | Lists HID devices (one entry per HID interface or top-level collection). |
| `quanta.usb.hid_open` | HID Open | Opens a HID device by ``path`` (from HID Discover) or by the filters (``index`` picks among several matches). |
| `quanta.usb.hid_read` | HID Read | Reads one input report (up to ``size`` bytes), waiting up to ``timeout`` ms (0 = do not wait). |
| `quanta.usb.hid_write` | HID Write | Sends an output report: ``report_id`` followed by the data. |
| `quanta.usb.hid_feature_report` | HID Feature Report | Gets (``get``: reads ``size`` bytes including the report id) or sends (``send``: ``report_id`` then the data) a feature report. |
| `quanta.usb.hid_close` | HID Close | Closes the HID device now (also done when the run ends). |

## quanta.video

Cameras and video files through OpenCV: discover cameras, open a camera as a resource, capture a live stream of timestamped frames or a single snapshot, read and write video files, convert and resize frames, encode JPEG or PNG and inspect frames. A background grabber with a bounded frame queue and explicit drop policies keeps capture from blocking the workflow. Includes simulated cameras (sim://) for testing without hardware. Images are NumPy arrays.

Version 0.1.0; folder `extensions/quanta-video/`; [README](../extensions/quanta-video/README.md).

- Python dependencies: `numpy>=1.24`, `opencv-python-headless>=4.8`
- Requires extensions: `quanta.numpy`
- Custom types: `quanta.video.frame`, `quanta.video.camera`
- Tested: Automated with simulated cameras and video files written and read by OpenCV. Real cameras: manual only.

| Node | Name | Summary |
|---|---|---|
| `quanta.video.cameras` | Camera List | Cameras OpenCV can open: probes indices 0 .. |
| `quanta.video.camera_open` | Camera Open | Opens a camera, stream URL or simulated camera and returns its handle. |
| `quanta.video.capture` | Camera Capture | Streams frames from a camera: each frame is emitted with its grab time, sequence, source frame index (gaps reveal drops) and ``dropped`` count. |
| `quanta.video.snapshot` | Camera Snapshot | One frame from a camera: the latest grabbed frame, or with ``fresh`` the next one grabbed after this activation (waits up to ``timeout``). |
| `quanta.video.camera_close` | Camera Close | Closes a camera or video source now. |
| `quanta.video.file_read` | Video File Read | Streams the frames of a video file (any format OpenCV's FFmpeg build reads), from frame ``start``, at most ``max_frames``. |
| `quanta.video.file_write` | Video File Write | Appends frames or images to a video file. |
| `quanta.video.convert` | Frame Convert | Converts a frame or image: color space, size (``width`` or ``height`` 0 keeps the aspect ratio; both 0 keep the size), flip and crop (``crop`` is x, y, width, height in pixels of the source). |
| `quanta.video.encode` | Frame Encode | Encodes a frame or image as JPEG or PNG bytes (for HTTP, MQTT, files or a dashboard). |
| `quanta.video.decode` | Frame Decode | Decodes JPEG, PNG, BMP or other image bytes (or reads an image file) into a frame. |
| `quanta.video.frame_info` | Frame Info | Size, channels, color, timing and source of a frame, or the counters of a video source (frames grabbed, dropped, read failures, queue fill). |

## quanta.visualization

Live and static visualization: Numerical Display, Text Display, Boolean Indicator, Gauge, Line Plot, Multi-channel Plot, Oscilloscope (auto, normal, single and free trigger), XY Plot, Scatter Plot, Spectrum Plot (FFT), Histogram, Heatmap (matrix and waterfall), Image Preview, Table and Candlestick Plot. Titles, axis labels, units, ranges, automatic scaling, linear and logarithmic axes, colors, channel names, bounded history and a display refresh rate independent of the data rate. Displays are declarative specs drawn by the editor and dashboard on the node and in an expanded view; long series are min/max downsampled and images are sent compressed. No backpressure on computation; headless runs keep only the latest display.

Version 0.1.0; folder `extensions/quanta-visualization/`; [README](../extensions/quanta-visualization/README.md).

- Python dependencies: `numpy>=1.24`
- Custom types: none
- Tested: Automated (no hardware involved).

| Node | Name | Summary |
|---|---|---|
| `quanta.visualization.number` | Numerical Display | Shows the latest number large, with its unit, the minimum and maximum seen and a trend line of the recent history. |
| `quanta.visualization.text` | Text Display | Shows values as text: the latest one and a scrolling list of the last ``history`` lines. |
| `quanta.visualization.indicator` | Boolean Indicator | A lamp: on for true values (or numbers above ``threshold``), off otherwise. |
| `quanta.visualization.gauge` | Gauge | A dial (or bar) between ``minimum`` and ``maximum`` with optional warning and alarm zones. |
| `quanta.visualization.line` | Line Plot | A scrolling line plot of a number stream. |
| `quanta.visualization.multi` | Multi-channel Plot | Several signals in one plot, overlaid or stacked: one channel per input (add inputs for more), and one per column of 2-D arrays and multichannel audio blocks. |
| `quanta.visualization.scope` | Oscilloscope | A triggered view of a sample stream: a window of ``window`` samples aligned on the moment the signal crosses ``level`` (rising or falling edge). |
| `quanta.visualization.xy` | XY Plot | y against x: pairs of numbers (or equal-length arrays) arriving on ``x`` and ``y``, kept for ``history`` points and joined by a line (a trajectory). |
| `quanta.visualization.scatter` | Scatter Plot | Points (x, y) without connecting lines, kept for ``history`` points. |
| `quanta.visualization.spectrum` | Spectrum Plot | The amplitude spectrum (FFT) of the latest ``size`` samples, computed only when the display refreshes. |
| `quanta.visualization.histogram` | Histogram | The distribution of the last ``history`` values in ``bins`` bins. |
| `quanta.visualization.heatmap` | Heatmap | A matrix as colors. |
| `quanta.visualization.image` | Image Preview | The latest image: video frames, NumPy arrays (gray (h, w), RGB(A) (h, w, 3\|4), uint8 or floats) or image files. |
| `quanta.visualization.table` | Table | Rows of values: dicts (one row, keys are columns), lists of dicts (several rows), lists (one row) or single values. |
| `quanta.visualization.candles` | Candlestick Plot | Open, high, low and close per period: numbers are aggregated into candles of ``period`` values (by count) or ``period`` seconds of value time (by time); dicts with open, high, low and close (optional time, volume) are candles already. |
