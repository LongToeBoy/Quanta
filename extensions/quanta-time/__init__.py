"""Time extension: timestamps, monotonic time, date and time with time zones, stopwatch, timer
and scheduled events. The controllable clocks (Virtual, Step, Accelerated) extend the existing
quanta.timing clocks and live there, so there is one Virtual Clock."""
from .nodes.datetimes import DATETIME_NODES
from .nodes.measure import MEASURE_NODES


def register(api):
    api.register_nodes(*DATETIME_NODES, *MEASURE_NODES)
