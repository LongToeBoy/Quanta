"""PyTorch extension: tensors, models, optimizers, datasets and loaders as native value types,
hardware-independent device management, training primitives and portable checkpoints.
PyTorch is a dependency of this extension only; the core never imports it."""
from .nodes.checkpoint import NODES as CHECKPOINT_NODES
from .nodes.common import ALL_TYPES, STATE
from .nodes.data import NODES as DATA_NODES
from .nodes.devices import NODES as DEVICE_NODES
from .nodes.models import NODES as MODEL_NODES
from .nodes.repro import NODES as REPRO_NODES
from .nodes.tensors import NODES as TENSOR_NODES
from .nodes.training import NODES as TRAINING_NODES


def register(api):
    for t in ALL_TYPES:
        api.register_type(t)
    # A plain state_dict (an OrderedDict from a Python Code node) is a model state; nodes check its entries.
    api.register_compatibility("core.dict", STATE)
    api.register_nodes(*DEVICE_NODES, *TENSOR_NODES, *DATA_NODES, *MODEL_NODES, *TRAINING_NODES,
                       *CHECKPOINT_NODES, *REPRO_NODES)
