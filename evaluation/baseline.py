"""Run against the frozen checkout using its interpreter and PYTHONPATH=. No data or model access."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from local_helper import gateway as g


def replay():
    now = datetime(2030, 5, 15, 12, tzinfo=timezone.utc)
    for question, start, end in [
        ("把这两天的交接排期列出来", "2030-05-15T08:00", "2030-05-16T18:00"),
        ("昨天晚上提到的远征，把附近两天都算上", "2030-05-12T06:00", "2030-05-15T08:00"),
        ("查所有编号", None, None),
        ("查两头", "2030-05-16T10:00", "2030-05-15T10:00"),
    ]:
        raw = dict(keywords=list("abcdefg"), remind=False, remember=False, correct=False, **{"from": start, "to": end})
        app = SimpleNamespace(vision=MagicMock(), pool=MagicMock(), dictionary=None, ctx=SimpleNamespace(embedder=None), stale=0)
        app.vision.ask.side_effect = [(raw, {}, 0), ({"words":[]}, {}, 0)]
        rec = {"usage": {}}
        with patch.object(g.dictionary, "load"), patch.object(g, "known_as", return_value=[]), patch.object(g, "_lacking", return_value=[]), \
             patch.object(g.query, "freshness_for", return_value={}), patch.object(g, "gather", return_value=("", [], 0, [])):
            g.Gateway.search(app, question, now, rec, g._Clock(), conversation="fixture", facts=[])
        yield dict(question=question, raw=raw, applied=rec["plan"], missing=rec["missing"])


if __name__ == "__main__":
    print(json.dumps(list(replay()), ensure_ascii=False, indent=2))
