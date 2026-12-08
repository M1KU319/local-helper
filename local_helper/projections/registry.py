"""登记所有投影器。新增一种存储：写一个 Projector 子类，加进这个列表。

每一轮按这个顺序跑：片段表排在全文前面，检索结果里片段的起止时间和帧编号从片段表读；
看图描述排在全文、向量前面，过期的描述先删掉，全文、向量就不会再收它。
"""

from __future__ import annotations

from . import Projector
from .describe import ScreenDescriptionsProjector
from .events import JsonLdEventsProjector
from .screen import ScreenSegmentsProjector
from .screen_video import ScreenVideoProjector
from .search import SearchProjector
from .timeseries import TimeseriesProjector
from .vectors import VectorProjector

REGISTRY: list[Projector] = [
    TimeseriesProjector(),
    ScreenSegmentsProjector(),
    ScreenVideoProjector(),
    ScreenDescriptionsProjector(),
    SearchProjector(),
    JsonLdEventsProjector(),
    VectorProjector(),
]
