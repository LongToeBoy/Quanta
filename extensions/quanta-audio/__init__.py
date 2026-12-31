"""Audio extension: microphone and speaker streams (sounddevice/PortAudio), audio files
(soundfile/libsndfile), audio blocks as NumPy arrays, simulated devices."""
from .nodes.common import BLOCK_TYPE
from .nodes.nodes import NODES
from .nodes.streams import STREAM_TYPE


def register(api):
    api.register_type(BLOCK_TYPE)
    api.register_type(STREAM_TYPE)
    api.register_nodes(*NODES)
