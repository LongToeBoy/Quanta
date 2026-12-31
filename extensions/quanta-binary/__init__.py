"""Binary extension. Standard library only (struct, binascii, zlib). For the length of a bytes
value use Collections > Length."""
from .nodes.bits import BIT_NODES
from .nodes.bytes_ import BYTES_NODES
from .nodes.checksums import CHECKSUM_NODES
from .nodes.packing import PACKING_NODES


def register(api):
    api.register_nodes(*BYTES_NODES, *PACKING_NODES, *BIT_NODES, *CHECKSUM_NODES)
