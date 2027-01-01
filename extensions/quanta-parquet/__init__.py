"""Parquet extension: Arrow table, record batch and schema types, Parquet reading and writing,
and table operations. PyArrow is a dependency of this extension only; the core never imports it."""
from .nodes.types import BATCH, BATCH_TYPE, SCHEMA_TYPE, TABLE, TABLE_TYPE
from .nodes.convert import CONVERT_NODES
from .nodes.io import IO_NODES
from .nodes.table import TABLE_NODES


def register(api):
    api.register_type(TABLE_TYPE)
    api.register_type(BATCH_TYPE)
    api.register_type(SCHEMA_TYPE)
    api.register_compatibility(BATCH, TABLE)  # a record batch may be wired into a table input
    api.register_nodes(*IO_NODES, *TABLE_NODES, *CONVERT_NODES)
