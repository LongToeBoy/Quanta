# PyTorch in QUANTA (`quanta.torch`)

`quanta.torch` (folder `extensions/quanta-torch/`, [README](../extensions/quanta-torch/README.md))
makes PyTorch objects first-class workflow values and provides the infrastructure around them:
device management, tensors, datasets and batching, forward passes, generic training primitives,
checkpoints and reproducibility. It is an ordinary extension (public SDK only) and task
agnostic: it contains no model zoo and no domain logic. Bring any `torch.nn.Module` from a Python
Code node or another extension; the Model Builder (MLP) exists for tests and examples.

## 1. Installation

The extension declares `torch` and `numpy>=1.24` and requires `quanta.numpy`. If PyTorch is
missing the extension fails to load on its own (Extensions shows the import error); nothing else
is affected. PyTorch ships separate wheels per accelerator; install the one that matches the
machine into QUANTA's environment, choosing the exact command with the selector at
<https://pytorch.org/get-started/locally/>:

| Build | Platforms | Install |
|---|---|---|
| CPU | Windows, Linux, macOS | `pip install torch --index-url https://download.pytorch.org/whl/cpu` (macOS: plain `pip install torch`) |
| CUDA (NVIDIA) | Windows, Linux | `pip install torch --index-url https://download.pytorch.org/whl/cuXXX` with the CUDA version from the selector; needs a recent NVIDIA driver, the CUDA runtime is bundled |
| ROCm (AMD) | Linux | `pip install torch --index-url https://download.pytorch.org/whl/rocmX.Y`; needs a ROCm-supported GPU and driver. The devices appear as torch device type `cuda` |
| MPS (Apple) | macOS 12.3+ on Apple silicon (or AMD GPUs) | the standard macOS wheel (`pip install torch`) |
| XPU (Intel) | Windows, Linux | `pip install torch --index-url https://download.pytorch.org/whl/xpu`; needs Intel GPU drivers |

Check the result with Available Devices: every registered backend is listed with its availability
and, when unavailable, the reason (for example "the installed PyTorch is a CPU-only build").

## 2. Types

| Type | Python value | Notes |
|---|---|---|
| `quanta.torch.tensor` | `torch.Tensor` | any device; previews show values only for CPU tensors (reading device memory would synchronize) |
| `quanta.torch.model` | `torch.nn.Module` | live and mutable: placement, training and state loading change it in place |
| `quanta.torch.optimizer` | `torch.optim.Optimizer` | owns the optimizer state; bound to one model's parameters |
| `quanta.torch.dataset` | `torch.utils.data.Dataset` | map-style or iterable |
| `quanta.torch.dataloader` | `torch.utils.data.DataLoader` | configuration only; iterators are opened by Batch Iterator and Training Step |
| `quanta.torch.model_state` | `ModelState` (read-only mapping of names to tensors) | independent of the architecture object; `core.dict` state_dicts connect to it |
| `quanta.torch.metrics` | `TrainingMetrics` (frozen dataclass) | step, epoch, loss, mean, min and first loss, grad norm, lr, samples, throughput, skipped steps |

Values travel by reference. Tensors, model states and metrics serialize for recordings (tensors
as CPU arrays with dtype); models, optimizers, datasets and loaders do not: use checkpoints.

## 3. Node inventory (60)

| Group (palette `Machine Learning/PyTorch/…`) | Nodes |
|---|---|
| Device (7) | Available Devices, Device Information, Device Selector, Device Memory Information, Backend Capability Detection, Tensor to Device, Model to Device |
| Tensor (17) | NumPy to Tensor, Tensor to NumPy, Tensor Constructor, Tensor Shape, Reshape, Transpose, Slice, Concatenate, Stack, Cast, Detach, Clone, Zeros, Ones, Random Tensor, Tensor Compare, Tensor to Number |
| Data (7) | Synthetic Regression Data, Tensor Dataset, DataLoader, Dataset Length, Dataset Subset, Dataset Information, Batch Iterator |
| Model (6) | Model Builder (MLP), Model Information, Model Parameter Information, Model Forward, Model Train Mode, Model Eval Mode |
| Optimizer (8) | Adam, AdamW, SGD, Optimizer Zero Grad, Optimizer Step, Backward, Gradient Clipping, Learning Rate Information |
| Loss (5) | MSE Loss, MAE Loss, Cross Entropy Loss, Binary Cross Entropy Loss, Quantile (Pinball) Loss |
| Training (2) | Training Step, Training Metrics |
| Checkpoint (5) | Model State, Model State Save, Model State Load, Checkpoint Save, Checkpoint Load |
| Reproducibility (3) | Random Seed, Deterministic Mode, Training Configuration |

The one-line summary of every node is in the [extension catalog](EXTENSIONS.md#quantatorch).

## 4. Devices and the backend registry

`nodes/backends.py` defines a `Backend` base class and a `BackendRegistry` (`REGISTRY`). The
bundled backends are `cpu`, `cuda`, `rocm` (a HIP build: `torch.version.hip` set, device type
`cuda`), `mps` and `xpu`. Each answers availability (with a reason), device count, names,
properties, memory, synchronize, seeding, RNG state, cache release and pinned-memory support;
capabilities are **probed** by running small tensor and matmul operations per precision
(float32, float64, float16, bfloat16) and autocast per precision, once per device, cached.
A new backend is a subclass registered with `REGISTRY.register(...)`; the tests register a fake
backend on torch's `meta` device to exercise selection, memory-based device choice, placement
and fallback without hardware.

Device Selector: `device = auto` takes the first available backend in `preference` order
(default `cuda,rocm,mps,xpu,cpu`); among several devices it picks the one with the most free
memory when that is known. Anything else (`cpu`, `cuda`, `cuda:1`, `mps`) is explicit. When a
request cannot be met, `fallback = error` (default) fails with each backend's reason and
`fallback = cpu` uses the CPU **and reports it** (`fell_back`, `reason`, a warning, the
`cpu_fallback` counter). The CPU is never chosen silently. Nodes that take a device string
(Tensor to Device, Model to Device, constructors) check it against the registry and refuse
unavailable backends and dtypes the probe found unsupported.

## 5. Ownership and the gradient lifecycle

* **Tensors** are treated as immutable: no node writes into an input tensor. Views (Reshape
  when possible, Transpose, Slice, Detach, NumPy to Tensor by default) share memory with their
  source; see the README table for every node. Clone before writing in a Python Code node.
* **Models and optimizers** are shared live objects. Model to Device, Training Step, Optimizer
  Step, Gradient Clipping, Model State Load and Checkpoint Load change them in place and publish
  the same object, so downstream nodes always see the current parameters.
* **Gradients**: Model Forward with `grad = enabled` records the graph (`no_grad` does not;
  `inference_mode` also skips version counters and its outputs can never be used for training).
  Backward accumulates into `param.grad` and fails clearly when the loss has no graph. Optimizer
  Step reads the gradients and updates in place; Optimizer Zero Grad clears them
  (`set_to_none` frees them). Training Step runs the whole cycle (zero_grad, forward, loss,
  backward, optional clipping, step) per batch.
* **Optimizer state** (Adam moments, step counts, momentum buffers) lives in the optimizer and
  follows its parameters. Create optimizers **after** Model to Device. Checkpoint Load restores
  it with `optimizer.load_state_dict`, which moves the state to the parameters' devices.

## 6. Update locks

Every node that updates a model or optimizer holds a per-object lock for the whole update
(objects keyed by identity, locks taken in a fixed order, so there is no deadlock).
`when_busy = error` (default) refuses an overlapping update with a message naming the holder;
`wait` queues for up to `timeout` seconds. Model Forward waits for a running update so it never
reads half-updated parameters. This makes accidental fan-out (two Training Steps on one model)
an explicit error instead of silently interleaved updates.

## 7. Training Step, batching and cancellation

Training Step takes a `batch` (`[inputs, targets]`), `inputs` and `targets`, or a `loader`
(`max_steps` batches per activation; 0 = one epoch). Losses: mse, mae, cross_entropy,
bce_with_logits, bce, quantile, or any callable on `loss_fn`. Options: gradient clipping
(`clip_norm`), gradient-norm tracking, bfloat16 autocast where probed, and `nonfinite` (a NaN or
infinite loss fails the node, or with `skip` skips the update and counts it). Batches on another
device are moved to the model's device (`move_batch`).

In loader mode the node checks for cancellation between steps: cancelling the run stops a long
epoch at the next step boundary (counter `cancelled_between_steps`), and the update lock is
released. Batch Iterator publishes one batch per `@exec` with `ready`, `epoch_end` and `end`
events; its iterator is a run-owned resource, closed (with loader worker processes) when the
run ends or is cancelled.

Optional inputs do not gate automatic activation (engine rule, see [TIMING.md](TIMING.md)).
Training Step uses `any_new`, so a batch or loader arriving after the model and optimizer still
triggers it, and it does nothing until data is present (counter `no_batch`). Drive nodes whose
optional inputs must be present (Checkpoint Save with an optimizer, Checkpoint Load with a path)
with `@exec` from the event that means "ready".

## 8. Checkpoints

Checkpoint Save writes `{format, version, model, optimizer, step, epoch, metrics, config,
environment, rng}`: every tensor detached and on the CPU, plain Python values otherwise, written
atomically (temporary file in the same folder, fsync, rename). Checkpoint Load and Model State
Load use `torch.load(weights_only=True, map_location="cpu")`: pickled objects (modules,
arbitrary classes) are refused, and corrupt files fail with a clear error. The architecture is
built separately and receives the parameters (`strict` reports missing and unexpected names).
Model State Save also writes `safetensors` when that optional package is installed. Relative
paths use `settings.files.base_directory`.

## 9. Reproducibility

* Nodes with a `seed` parameter (Model Builder, Random Tensor, Synthetic Regression Data,
  DataLoader shuffling) use **private generators**: their results depend only on the seed, not
  on other nodes running concurrently in other threads, and they never touch the global
  generator. The MLP builder reproduces PyTorch's default initialization after
  `torch.manual_seed(seed)` exactly.
* Random Seed seeds the global generators (torch on every available backend, optionally Python
  and NumPy); operations that draw from them (dropout) follow it. These are process-wide: order
  them with `@done`.
* Deterministic Mode sets `torch.use_deterministic_algorithms` (and cuDNN deterministic,
  benchmark off), restored when the run ends. On CUDA, deterministic cuBLAS also needs
  `CUBLAS_WORKSPACE_CONFIG` set before QUANTA starts; the node reports when it is missing.
* Checkpoints store generator states (`rng = torch` or `all`); Checkpoint Load restores those the
  current machine supports and reports the rest as skipped.

Limits: bit-identical results hold for the same PyTorch build, the same backend and the same
thread count. Different CPUs (instruction sets), thread counts, accelerators, drivers and
PyTorch versions can change floating-point results; GPU kernels may be nondeterministic unless
Deterministic Mode is on, and some operations have no deterministic implementation (they then
fail, or warn with `warn_only`).

## 10. Hardware support

| Backend | Status | Notes |
|---|---|---|
| CPU (x86-64) | **VERIFIED** | Windows, Python 3.13, torch 2.16.0+cpu, Intel (AVX2), 12 threads. All automated tests and the example run here. Probed: float32, float64, float16, bfloat16 tensors and matmul; autocast float16 and bfloat16; channels_last |
| CPU (ARM64, other OS) | DOCUMENTED | same code path; not run |
| NVIDIA CUDA | THEORETICAL | implemented with `torch.cuda` (memory via `mem_get_info`, TF32 and cuDNN flags, pinned memory); tests skip without CUDA |
| AMD ROCm | THEORETICAL | HIP builds detected with `torch.version.hip`, shared `torch.cuda` API; not run |
| Apple MPS | THEORETICAL | `torch.backends.mps` / `torch.mps`; float64 is expected to be reported unsupported by the probe; tests skip |
| Intel XPU | THEORETICAL | `torch.xpu` when present; not run |
| Fake backend (`meta` device) | VERIFIED | registry, selection, fallback and placement tests |

"THEORETICAL" means written against PyTorch's documented APIs and never executed on that
hardware; expect to fix details when first run there.

## 11. Measured on the CPU

Training Step in loader mode (Adam, shuffled DataLoader, 12 threads, Intel AVX2, torch 2.16.0+cpu):

| Model | Batch | Steps/s (wall, incl. loading) | Samples/s |
|---|---|---|---|
| MLP 4 → 64 → 64 → 1, MSE | 32 | ~820 | ~26,000 |
| MLP 784 → 256 → 10, cross entropy | 128 | ~295 | ~38,000 |

The example workflow (40 epochs of 8 batches, plus a checkpoint save, safe load and two
full-data evaluations per epoch) completes in about 2.5 s including engine startup. The first
optimizer constructed in a process takes about 1 s (PyTorch imports its compiler stack lazily);
optimizer nodes run in a worker thread so this does not block the event loop.

## 12. Known limitations

* No automatic mixed-precision loss scaling (GradScaler): Training Step's autocast is bfloat16
  only; Model Forward also offers float16 for inference.
* DataLoader `num_workers > 0` needs picklable datasets; on Windows and macOS workers are
  spawned processes (slow start). Accelerator tensors in datasets need `num_workers = 0`.
* No learning-rate schedulers, distributed or multi-GPU training, `torch.compile`, or model
  export; build them in Python Code nodes on top of the shared types.
* Optional inputs do not gate automatic activation (section 7).
* Models, optimizers, datasets and loaders are not recordable values; checkpoint instead.
* Tensor previews show values only for CPU tensors up to 100,000 elements.
* Global seeding and deterministic mode are process-wide and affect every concurrently running
  workflow.
