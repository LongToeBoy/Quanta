"""NumPy extension: the ``quanta.numpy.ndarray`` type and array nodes. NumPy is a dependency of
this extension only; the core never imports it."""
from .nodes.common import ARRAY, ARRAY_TYPE
from .nodes.convert import CONVERT_NODES
from .nodes.create import CREATE_NODES
from .nodes.fft import FFT_NODES
from .nodes.arith import MATH_NODES
from .nodes.shape import SHAPE_NODES


def register(api):
    api.register_type(ARRAY_TYPE)
    # Lists and numbers may be wired straight into array inputs; nodes convert them with np.asarray.
    api.register_compatibility("core.list", ARRAY)
    api.register_compatibility("core.number", ARRAY)
    api.register_nodes(*CREATE_NODES, *SHAPE_NODES, *MATH_NODES, *FFT_NODES, *CONVERT_NODES)
