"""出错怎么写进日志和状态。"""

from __future__ import annotations

import traceback
from pathlib import Path


def where(e: BaseException) -> str:
    """日志、投影器的状态、采集器的书签里写的出错：只有类型和最后几层的文件、行号，不带异常的内容。里面可能有模型的回答、数据库报出来的那一行、
    信和屏幕上的字、真名，挂不到哪一条记录上，彻底删除（erase.py）清不到。"""
    frames = traceback.extract_tb(e.__traceback__)[-3:]
    return f"{type(e).__name__}（{' ← '.join(f'{Path(f.filename).name}:{f.lineno}' for f in reversed(frames))}）"
