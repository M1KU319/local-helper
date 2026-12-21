"""登记所有投影器。新增一种存储：写一个 Projector 子类，加进这个列表。

每一轮按这个顺序跑：片段表排在全文前面，检索结果里片段的起止时间和帧编号从片段表读；
看图描述、总结排在全文、向量前面，过期的描述、总结先删掉，全文、向量就不会再收它；
总结排在描述后面，它的资料里有描述。
口述备忘的文字（voice_transcripts）也排在全文、向量前面：删掉的备忘，它那一行先删。
扫名字（name_scan）排在口述备忘的文字后面：转写好一条、它那一行先删再写。
erase_rules 不投影任何东西，只带一个后台活：每天照删除规则只删图（erase.py）。
"""

from __future__ import annotations

from ..erase import EraseRulesProjector
from . import Projector
from .chat import ChatProjector
from .describe import ScreenDescriptionsProjector
from .events import CalendarEventsProjector, JsonLdEventsProjector
from .gateway_codes import GatewayCodesProjector
from .name_scan import NameScanProjector
from .screen import ScreenSegmentsProjector
from .screen_video import ScreenVideoProjector
from .search import SearchProjector
from .summary import ScreenSummariesProjector
from .timeseries import TimeseriesProjector
from .vectors import VectorProjector
from .voice import VoiceTranscriptsProjector

REGISTRY: list[Projector] = [
    TimeseriesProjector(),
    ScreenSegmentsProjector(),
    ScreenVideoProjector(),
    ScreenDescriptionsProjector(),
    ScreenSummariesProjector(),
    VoiceTranscriptsProjector(),
    SearchProjector(),
    NameScanProjector(),
    JsonLdEventsProjector(),
    CalendarEventsProjector(),
    GatewayCodesProjector(),
    ChatProjector(),
    VectorProjector(),
    EraseRulesProjector(),
]
