# quanta-numpy

NumPy arrays as a first-class value type, plus the array nodes other extensions build on
(audio, video, plots). Dependency: `numpy` (1.24+). No capabilities.

Type: `quanta.numpy.ndarray` (validated, previewed with shape and dtype, serialized as dtype,
shape and a JSON list of values; complex arrays as real and imaginary lists). Compatibility rules let `core.list` and
`core.number` connect to array inputs; they are converted with `numpy.asarray`.

## Nodes (44)

| Group | Nodes |
|---|---|
| Create | Array (from a list or JSON, optional dtype), Zeros, Ones, Full, Arange, Linspace, Copy Array |
| Shape | Reshape, Flatten, Transpose, Broadcast To, Concatenate, Stack (`arrays` list and/or `a`, `b`, `c`), Slice (NumPy index text such as `::2, 1`), Cast (`astype`), Array Information |
| Math | Add, Subtract, Multiply, Divide, Power (input `b` or parameter `b`), Elementwise Binary (choice of operator), Elementwise Function (abs, sqrt, exp, log, sin, ...), Clip, Matrix Multiply, Dot Product (`conjugate` uses `vdot`), Norm |
| Reductions | Mean, Std (`ddof`), Min, Max, Sum; each with `axis`, `keepdims` and `ignore_nan` |
| FFT | FFT, Inverse FFT, Real FFT, Inverse Real FFT (`n`, `axis`, `norm`), FFT Frequencies (from `n`, a signal or a parameter; `sample_rate`, `real`, `shift`), FFT Shift, Magnitude (linear, power or dB; `normalize`; one-sided scaling that leaves DC and Nyquist alone), Phase (radians or degrees, `unwrap`), Window (hann, hamming, blackman, bartlett, rectangular; outputs the coherent `gain`) |
| Convert | Array to List, Bytes to Array (zero-copy `frombuffer`; dtype, byte order, offset, count, shape), Array to Bytes |

Every math node outputs `result`; reductions of a whole array also output `value` as a plain
number. Errors in NumPy (shape mismatch, bad axis) become node errors with the shapes in the
message. `errors` chooses what floating point problems (division by zero, overflow, invalid) do:
`ignore` gives inf or nan, `raise` fails the node.

## Ownership and mutation

Arrays travel between nodes by reference, so the rules below keep them safe without copying:

* Nodes never modify an input array. Results are new arrays or **read-only views**
  (Reshape, Flatten when possible, Transpose, Broadcast To, Slice, Bytes to Array). A read-only
  view shares memory with its source; writing to it raises `ValueError`.
* Code that needs to write (for example a Python node) calls Copy Array, or `arr.copy()`.
* Producers in other extensions follow the same rule: audio blocks and video frames are
  read-only, so one capture can fan out to many consumers without copies.
* Sizes are limited to 200 million elements per array (`MAX_ELEMENTS`) so a wrong shape fails
  fast instead of exhausting memory.

## Tested and untested

`tests/test_numpy_extension.py` covers creation, shapes and views, broadcasting, reductions,
FFT round trips and spectrum scaling, windows, byte conversion, and arrays passed by reference
through a workflow.
Not tested: complex dtypes in every node, very large arrays (beyond about 10 million elements).
