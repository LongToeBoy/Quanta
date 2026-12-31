"""Video extension: cameras and video files (OpenCV), frames as NumPy arrays, simulated cameras."""
from .nodes.camera import CAMERA_TYPE
from .nodes.common import FRAME_TYPE
from .nodes.nodes import NODES


def register(api):
    api.register_type(FRAME_TYPE)
    api.register_type(CAMERA_TYPE)
    api.register_nodes(*NODES)
