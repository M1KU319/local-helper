"""出错怎么写进日志和报告。"""

from __future__ import annotations

import traceback
from pathlib import Path


def where(e: BaseException) -> str:
    """日志、备份和恢复演练的报告、删除没做成的原因里写的出错：只有类型和最后几层的文件、行号，不带异常的内容。里面可能有数据库报出来的那一行、
    记录里的字、真名，挂不到哪一条记录上，彻底删除（erase.py）清不到。"""
    frames = traceback.extract_tb(e.__traceback__)[-3:]
    return f"{type(e).__name__}（{' ← '.join(f'{Path(f.filename).name}:{f.lineno}' for f in reversed(frames))}）"
