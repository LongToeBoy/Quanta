# quanta-torch

PyTorch infrastructure for QUANTA: tensors, models, optimizers, datasets and data loaders as
native value types, hardware-independent device management, generic training primitives,
portable checkpoints and reproducibility controls. Task agnostic: the only model it builds is a
small MLP for tests and examples; any `torch.nn.Module` (from a Python Code node or another
extension) works with every node.

Dependencies: `torch`, `numpy` (1.24+). Requires `quanta.numpy` (for array conversion).
Capabilities: `filesystem` (checkpoints), `hardware` (accelerators). Uses only the public SDK.
Full reference: [docs/TORCH.md](../../docs/TORCH.md).

## Types

| Type | Value | Metadata |
|---|---|---|
| `quanta.torch.tensor` | `torch.Tensor` on any device | shape, dtype, device, requires_grad, grad_fn, bytes |
| `quanta.torch.model` | `torch.nn.Module` (live, mutable) | class, parameters, trainable, devices, dtypes, mode |
| `quanta.torch.optimizer` | `torch.optim.Optimizer` | class, groups, learning rates, state entries |
| `quanta.torch.dataset` | `torch.utils.data.Dataset` | class, length, iterable |
| `quanta.torch.dataloader` | `torch.utils.data.DataLoader` | batch size, batches, workers, pinned memory |
| `quanta.torch.model_state` | read-only mapping name → tensor (a `state_dict`) | entries, values, bytes, devices, dtypes |
| `quanta.torch.metrics` | frozen `TrainingMetrics` | step, epoch, loss, mean/min/initial loss, grad norm, lr, throughput |

All are passed **by reference**; nothing is copied between nodes. Tensors, model states and
metrics can be serialized for recordings; models, optimizers, datasets and loaders cannot
(checkpoint them instead). A plain `state_dict` (`core.dict`) connects to model-state inputs.

## Nodes (60)

| Group | Nodes |
|---|---|
| Device | Available Devices, Device Information, Device Selector (`auto`, a backend or `cuda:1`; `fallback` error or cpu, always reported), Device Memory Information, Backend Capability Detection (probed precisions, autocast, TF32, cuDNN, channels_last, pinned memory), Tensor to Device, Model to Device |
| Tensor | NumPy to Tensor, Tensor to NumPy, Tensor Constructor, Tensor Shape, Reshape, Transpose, Slice, Concatenate, Stack, Cast, Detach, Clone, Zeros, Ones, Random Tensor, Tensor Compare, Tensor to Number |
| Data | Synthetic Regression Data, Tensor Dataset, DataLoader, Dataset Length, Dataset Subset, Dataset Information, Batch Iterator |
| Model | Model Builder (MLP), Model Information, Model Parameter Information, Model Forward (`grad` enabled, no_grad or inference_mode; `autocast`), Model Train Mode, Model Eval Mode |
| Optimizer | Adam, AdamW, SGD, Optimizer Zero Grad, Optimizer Step, Backward, Gradient Clipping, Learning Rate Information |
| Loss | MSE, MAE, Cross Entropy, Binary Cross Entropy (with logits by default), Quantile (Pinball) |
| Training | Training Step, Training Metrics |
| Checkpoint | Model State, Model State Save, Model State Load, Checkpoint Save, Checkpoint Load |
| Reproducibility | Random Seed, Deterministic Mode, Training Configuration |

Palette: `Machine Learning/PyTorch/<group>`.

## Memory: sharing, allocation and gradients

No node modifies an input tensor in place. Nodes that change a **model or optimizer** (placement,
training, state loading) change the live object and publish the same object.

| Node | Memory | Gradient tracking |
|---|---|---|
| NumPy to Tensor | **shares** the array's memory (`torch.from_numpy`); copies with `copy`, a dtype change, non-native byte order, or a read-only array under `readonly = copy` (default) | off unless `requires_grad` |
| Tensor to NumPy | **shares** for CPU tensors (the array is read-only); copies from other devices, for bfloat16 (→ float32) and with `copy` | dropped (detached) |
| Reshape | view when the layout allows, else a copy (`torch.reshape`) | kept |
| Transpose, Slice | always a view | kept |
| Detach | view, shares memory | removed |
| Clone | new memory | kept (flows back to the source) unless `detach` |
| Cast | new memory; the input itself when the dtype already matches | kept for float → float |
| Concatenate, Stack | new memory | kept |
| Tensor to Device | new memory on the target; the input itself when already there | kept |
| Tensor Constructor, Zeros, Ones, Random Tensor, Synthetic Regression Data | new memory | `requires_grad` parameter (data: off) |
| Tensor Dataset, Dataset Subset | references, no copy | unchanged |
| Model Forward | new output | graph recorded only with `grad = enabled` |
| Model State (`clone` on) | detached CPU copies | none |
| Model State (`clone` off) | the model's own tensors | none (state_dict tensors are detached) |
| Tensor to NumPy, Tensor Compare, Tensor to Number, losses' `value` | read values: wait for the device | - |

A view shares memory with its source: treat every tensor you receive as read-only (clone it
before writing). NumPy arrays from `quanta.numpy` are usually read-only views; NumPy to Tensor
therefore copies them by default (`readonly = share` shares anyway, `error` refuses).

## Devices

CPU is first class and always available. CUDA, ROCm (HIP builds; torch device type `cuda`),
Apple MPS and Intel XPU are detected at runtime from the installed PyTorch build; unavailable
backends are listed with the reason. Device Selector never falls back silently: `fallback =
error` (default) fails with every backend's reason, `fallback = cpu` uses the CPU and reports it
(`fell_back`, `reason`, a warning log and the `cpu_fallback` counter). Precisions and autocast
are **probed** per device (small operations, cached), so nodes refuse unsupported dtypes with a
clear message (for example float64 on MPS). New backends plug into the registry
(`nodes/backends.py`: subclass `Backend`, `REGISTRY.register(...)`).

## Training and concurrency

Training Step is model-, loss- and dataset-agnostic: a `batch` (`[inputs, targets]`, as Batch
Iterator publishes it), `inputs` + `targets`, or a `loader` (up to `max_steps` batches per
activation, 0 = one epoch). `loss_fn` accepts any callable. It checks for cancellation between
steps, so a cancelled run stops a long epoch at the next step boundary.

Every node that updates a model or optimizer (Training Step, Optimizer Step, Optimizer Zero
Grad, Gradient Clipping, Model to Device, state and checkpoint nodes) takes a per-object update
lock. Overlapping updates of the same model are refused (`when_busy = error`, default) or
queued (`wait`, up to `timeout` seconds); Model Forward waits for a running update.

**Automatic activation.** Optional inputs do not gate automatic activation (an engine rule).
Training Step therefore activates on any new input (`any_new`) and does nothing until a batch or
loader has arrived (`no_batch` counter). For nodes with optional inputs that must be present
(Checkpoint Save's optimizer, Checkpoint Load's path), drive them with `@exec` from the event
that means "ready", as the example does (`save.@done → load.@exec`).

## Checkpoints

Files hold CPU tensors and plain values only, are written atomically (temporary file + rename)
and are loaded with `torch.load(weights_only=True, map_location="cpu")`: no model object is
ever unpickled, and a checkpoint saved on one backend loads on any other. Checkpoint Save stores
the model state, optimizer state, step, epoch, metrics, configuration, environment (library
versions, platform) and generator states (`rng`: none, torch, all). Load the model into an
architecture built separately (MLP builder, Python Code node); Checkpoint Load restores the
optimizer state and, with `restore_rng`, the generators. Relative paths use
`settings.files.base_directory`.

## Example

`workflows/example-torch-verification.json`: synthetic regression, MLP, Adam, one epoch per Step
Clock tick for 40 epochs (forward, loss, backward and update inside Training Step), loss plot,
and after every epoch a checkpoint saved, reloaded into a separately built model and checked:
the restored model's full-data loss must equal the trained model's exactly. CPU by default; set
the Device node to `auto`, `cuda`, `rocm`, `mps` or `xpu`.

## Tested and untested

Automated (pytest, `tests/test_torch_*.py`) on Windows, Python 3.13, torch 2.16.0+cpu, CPU only:
types, devices (with a fake registered backend on the `meta` device for selection, placement and
fallback), tensors and memory sharing, datasets and the batch iterator (epochs, reset, worker
shutdown), forward in each gradient mode, losses, training step, overlap locks, cancellation,
checkpoint round trips (optimizer, RNG, unsafe files refused), reproducibility, and the example
workflow. CUDA, ROCm, MPS and XPU paths are implemented against PyTorch's documented APIs but
**not verified**: their tests are skipped without the hardware.
