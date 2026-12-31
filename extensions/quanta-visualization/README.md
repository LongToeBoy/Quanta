# QUANTA visualization

Live displays for any workflow value. Each node keeps a bounded history, downsamples it, and
sends a small display spec at most `refresh_hz` times per second (coalesced by the engine), so a
fast signal never floods the editor. Headless runs keep the latest display in
`RunResult.displays`. Display kinds and the engine behaviour are described in
[docs/VISUALIZATION.md](../../docs/VISUALIZATION.md).

Requires `numpy>=1.24`. OpenCV is used for JPEG image previews when it is installed; otherwise
images are sent as PNG.

| Node | Identifier | Shows |
|---|---|---|
| Numerical Display | `quanta.visualization.number` | The latest number, formatted, with min, max and a trend line |
| Text Display | `quanta.visualization.text` | The latest values as text, with a scroll-back of `history` lines |
| Boolean Indicator | `quanta.visualization.indicator` | A lamp with on and off labels and colours |
| Gauge | `quanta.visualization.gauge` | A dial or bar between minimum and maximum, with warning and alarm zones |
| Line Plot | `quanta.visualization.line` | A scrolling plot of numbers, arrays (one line per channel) or audio blocks |
| Multi-channel Plot | `quanta.visualization.multi` | Several inputs overlaid or stacked; add inputs in the Ports section |
| Oscilloscope | `quanta.visualization.scope` | Triggered sweeps: free, auto, normal or single; rising or falling edge; pre-trigger |
| XY Plot | `quanta.visualization.xy` | y against x, as a line |
| Scatter Plot | `quanta.visualization.scatter` | y against x, as points |
| Spectrum Plot | `quanta.visualization.spectrum` | Magnitude spectrum (windowed FFT) with peak marker, in dB, linear or power |
| Histogram | `quanta.visualization.histogram` | Distribution of recent values, fixed or automatic range |
| Heatmap | `quanta.visualization.heatmap` | A 2-D array, or 1-D rows as a waterfall, with a colormap |
| Image Preview | `quanta.visualization.image` | Video frames, image arrays or image files, scaled down |
| Table | `quanta.visualization.table` | The latest rows of dicts, lists or values |
| Candlestick Plot | `quanta.visualization.candles` | Open, high, low, close per count or time period |

Every node has `title`, `refresh_hz` (0.1 to 60) and a `clear` event. Plots also have
`max_points`, axis labels and units, automatic or fixed ranges, log axes and series colours.
Counters: `history_evicted`, `display_decimated` and the engine's `display_coalesced`.

The demo **Display** node (`quanta.demo.display`) stays as a minimal text output for tests and
examples. Text Display covers the same use with history and formatting.

## Limitations

* Plots are drawn on a 2-D canvas; there is no zoom or pan yet (enlarge a display, or set fixed
  ranges).
* Spectrum Plot uses NumPy's FFT on the latest `size` samples; there is no averaging across
  frames. Set `input = spectrum` to plot a magnitude array you computed yourself (for example
  with `quanta.numpy` Window, FFT and Magnitude); the x axis then spans 0 to `sample_rate / 2`.
* Image Preview does not decode compressed video itself; connect frames from `quanta-video`.
