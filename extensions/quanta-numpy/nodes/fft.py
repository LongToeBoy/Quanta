"""Discrete Fourier transforms and spectra (numpy.fft)."""
from __future__ import annotations

import numpy as np

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import ARRAY, as_array, check_size, guarded

CAT = "NumPy/FFT"
NORM = Parameter("choice", default="backward", choices=("backward", "ortho", "forward"),
                 description="scaling: backward scales the inverse by 1/n, ortho both by 1/sqrt(n), "
                             "forward the forward transform by 1/n")


def _fft(ident, name, fn, doc, *, n_desc):
    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        if a.ndim == 0:
            raise NodeError("the transform needs at least one dimension")
        p = self.parameters
        n = p["n"] or None
        ax = p["axis"]
        if not -a.ndim <= ax < a.ndim:
            raise NodeError(f"axis {ax} is out of range for an array with {a.ndim} dimension(s)")
        if n is not None:
            check_size(a.size // max(1, a.shape[ax]) * n)
        return {"result": guarded("ignore", fn, a, n=n, axis=p["axis"], norm=p["norm"])}

    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name, "category": CAT,
        "inputs": {"array": Input(ARRAY)}, "outputs": {"result": Output(ARRAY)},
        "parameters": {"n": Parameter("int", default=0, minimum=0, description=n_desc),
                       "axis": Parameter("int", default=-1), "norm": NORM},
        "process": process})


class FFTFrequencies(Node):
    """The frequency of every bin of an FFT of length ``n`` at ``sample_rate`` (Hz when the rate is
    in Hz). ``real`` gives the bins of Real FFT (n // 2 + 1 values); ``shift`` orders them from
    negative to positive like FFT Shift. ``n`` comes from the ``n`` input, the length of ``signal``
    along its last axis, or the parameter."""
    identifier = "quanta.numpy.fftfreq"
    display_name = "FFT Frequencies"
    category = CAT
    run_in_thread = False
    inputs = {"n": Input("core.int", optional=True), "signal": Input(ARRAY, "take n from its last axis", optional=True)}
    outputs = {"frequencies": Output(ARRAY), "resolution": Output("core.float", description="bin spacing")}
    parameters = {"n": Parameter("int", default=1024, minimum=1),
                  "sample_rate": Parameter("float", default=1.0, minimum=1e-12, unit="Hz"),
                  "real": Parameter("bool", default=True), "shift": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        p = self.parameters
        if inputs.get("n") is not None:
            n = inputs["n"]
        elif inputs.get("signal") is not None:
            s = as_array(inputs["signal"], "signal")
            if s.ndim == 0:
                raise NodeError("signal: needs at least one dimension")
            n = s.shape[-1]
        else:
            n = p["n"]
        if n < 1:
            raise NodeError("n must be at least 1")
        check_size(n)
        d = 1.0 / p["sample_rate"]
        f = np.fft.rfftfreq(n, d) if p["real"] else np.fft.fftfreq(n, d)
        if p["shift"] and not p["real"]:
            f = np.fft.fftshift(f)
        return {"frequencies": f, "resolution": p["sample_rate"] / n}


class FFTShift(Node):
    """Moves the zero-frequency bin to the centre (``inverse`` undoes it)."""
    identifier = "quanta.numpy.fftshift"
    display_name = "FFT Shift"
    category = CAT
    inputs = {"array": Input(ARRAY)}
    outputs = {"result": Output(ARRAY)}
    parameters = {"axis": Parameter("int", default=-1), "inverse": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        fn = np.fft.ifftshift if self.parameters["inverse"] else np.fft.fftshift
        return {"result": guarded("ignore", fn, as_array(inputs["array"]), axes=self.parameters["axis"])}


class Magnitude(Node):
    """Absolute value of (complex) spectrum bins. ``db`` gives 20*log10(|x| / reference), with
    values below ``floor_db`` clamped so silence does not give -inf. ``normalize`` divides by n
    first, where n is the signal length: ``length``, or the size of the last axis (for ``one_sided``
    Real FFT bins, 2 * (bins - 1); set ``length`` for odd signal lengths). A full-scale sine then
    reads 0.5, or 1.0 with ``one_sided``, which doubles the bins of a Real FFT except DC and Nyquist."""
    identifier = "quanta.numpy.magnitude"
    display_name = "Magnitude"
    category = CAT
    inputs = {"array": Input(ARRAY)}
    outputs = {"result": Output(ARRAY)}
    parameters = {"scale": Parameter("choice", default="linear", choices=("linear", "power", "db")),
                  "normalize": Parameter("bool", default=False),
                  "length": Parameter("int", default=0, minimum=0, description="n for normalize (0 = axis size)"),
                  "one_sided": Parameter("bool", default=False, description="double the bins of a Real FFT"),
                  "reference": Parameter("float", default=1.0, minimum=1e-300),
                  "floor_db": Parameter("float", default=-200.0)}

    def process(self, inputs, ctx):
        p = self.parameters
        a = as_array(inputs["array"])
        m = np.abs(a)
        if m.dtype.kind in "biu":
            m = m.astype(np.float64)
        elif np.shares_memory(m, a):
            m = m.copy()
        bins = a.shape[-1] if a.ndim else 1
        n = p["length"] or (2 * (bins - 1) if p["one_sided"] else bins)
        if p["normalize"]:
            m /= max(n, 1)
        if p["one_sided"] and a.ndim:
            m *= 2.0
            m[..., 0] /= 2.0  # DC and (for even n) Nyquist appear once in a full spectrum
            if n % 2 == 0 and bins > 1 and bins == n // 2 + 1:
                m[..., -1] /= 2.0
        if p["scale"] == "power":
            m **= 2
        elif p["scale"] == "db":
            with np.errstate(divide="ignore"):
                m = 20.0 * np.log10(m / p["reference"])
            m = np.maximum(m, p["floor_db"])
        return {"result": m}


class Phase(Node):
    """Angle of complex values (``numpy.angle``), in radians or degrees, optionally unwrapped
    along the last axis to remove 2*pi jumps."""
    identifier = "quanta.numpy.phase"
    display_name = "Phase"
    category = CAT
    inputs = {"array": Input(ARRAY)}
    outputs = {"result": Output(ARRAY)}
    parameters = {"unit": Parameter("choice", default="radians", choices=("radians", "degrees")),
                  "unwrap": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        ph = np.angle(as_array(inputs["array"]))
        if self.parameters["unwrap"] and ph.ndim:
            ph = np.unwrap(ph)
        return {"result": np.degrees(ph) if self.parameters["unit"] == "degrees" else ph}


WINDOWS = {"hann": np.hanning, "hamming": np.hamming, "blackman": np.blackman, "bartlett": np.bartlett,
           "rectangular": np.ones}


class Window(Node):
    """Multiplies the last axis by a window function to reduce spectral leakage before an FFT.
    Without a ``signal`` it outputs the window itself (``length`` samples). ``gain`` is the
    window's mean (divide magnitudes by it to correct the amplitude)."""
    identifier = "quanta.numpy.window"
    display_name = "Window"
    category = CAT
    inputs = {"signal": Input(ARRAY, optional=True)}
    outputs = {"result": Output(ARRAY), "gain": Output("core.float")}
    parameters = {"window": Parameter("choice", default="hann", choices=tuple(WINDOWS)),
                  "length": Parameter("int", default=1024, minimum=1, description="used without a signal")}

    def process(self, inputs, ctx):
        s = inputs.get("signal")
        if s is not None:
            s = as_array(s, "signal")
        n = self.parameters["length"] if s is None else (s.shape[-1] if s.ndim else 0)
        if n < 1:
            raise NodeError("signal: needs at least one dimension and one sample")
        check_size(n)
        w = WINDOWS[self.parameters["window"]](n)
        out = w if s is None else s * w
        return {"result": out, "gain": float(w.mean())}


FFT_NODES = [
    _fft("quanta.numpy.fft", "FFT", np.fft.fft, "Discrete Fourier transform along ``axis`` (complex result).",
         n_desc="length: pad with zeros or crop (0 = axis size)"),
    _fft("quanta.numpy.ifft", "Inverse FFT", np.fft.ifft, "Inverse discrete Fourier transform (complex result).",
         n_desc="output length (0 = axis size)"),
    _fft("quanta.numpy.rfft", "Real FFT", np.fft.rfft, "Fourier transform of a real signal: the n // 2 + 1 "
         "non-negative frequency bins.", n_desc="length: pad with zeros or crop (0 = axis size)"),
    _fft("quanta.numpy.irfft", "Inverse Real FFT", np.fft.irfft, "Real signal from Real FFT bins. Set n to "
         "the original length (0 gives 2 * (bins - 1)).", n_desc="output length (0 = 2 * (bins - 1))"),
    FFTFrequencies, FFTShift, Magnitude, Phase, Window,
]
