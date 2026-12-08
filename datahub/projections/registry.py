"""登记所有投影器。新增一种存储：写一个 Projector 子类，加进这个列表。"""

from __future__ import annotations

from . import Projector
from .events import JsonLdEventsProjector
from .search import SearchProjector
from .timeseries import TimeseriesProjector
from .vectors import VectorProjector

REGISTRY: list[Projector] = [
    TimeseriesProjector(),
    SearchProjector(),
    JsonLdEventsProjector(),
    VectorProjector(),
]
