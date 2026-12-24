"""一条记录太大的两种样子，彻底删除都认得（local_helper/erase.py）：
payload 超过 512 KB 的，搬运器把全文存成它的一个文件（role 是 payload），记录里每段字都截短、记 cut；一次解析放不下的分成几条。
数据是编的：要删的字都带 kd7。"""

from __future__ import annotations

import pytest
from conftest import ms
from late import cut_short, everywhere
from test_erase_late import D, folders, left, restart, wipe
from test_screen_descriptions import jpeg

from local_helper import erase
from local_helper.blobstore import blob_key
from local_helper.erase import Rule, Scope

TITLE = "很长很长的一个对话标题 kd7title"
APP = "Some Application"


def cut(env, kind: str, ext_id: str, t: str, payload: dict, **kw) -> dict:
    return cut_short(env, kind, ext_id, ms(D + t), payload, **kw)


def whole_file(rec: dict) -> str:
    return blob_key(next(b["sha256"] for b in rec["blobs"] if b["role"] == "payload"))


def alive(env) -> list[str]:
    return env.scalar("SELECT coalesce(json_agg(ext_id ORDER BY ext_id), '[]') FROM records WHERE erased_by IS NULL AND kind LIKE 'screen.%%'")


def screenful(env, t: str, i: str, app: str, title: str) -> list[dict]:
    """一个 App 里的一个对话：帧、指向它的事件、解析、对话、消息，每一条都放不下、截短了。"""
    f, conv, msg = f"monitor_3-{ms(D + t)}", f"conversation-{i}", f"message-{i}"
    run = {"id": int(i), "app": app, "items": [{"item": conv, "kind": "conversation", "parent_local_id": None}, {"item": msg, "kind": "message"}]}
    return [cut(env, "screen.frame", f, t, {"app": app, "window": title, "text": f"kd7 画面 {i}" * 50, "display": "monitor_3", "width": None, "height": None}),
            cut(env, "screen.ui_event", f"event-{i}", t, {"app_name": app, "element_value": "kd7" * 50, "frame_ext_id": f}),
            cut(env, "screen.semantic_run", f"run-{i}", t, run),
            cut(env, "screen.conversation", conv, t, {"title": title, "app": app, "run_id": int(i)}),
            cut(env, "screen.message", msg, t, {"body": "kd7 说的话" * 50, "actor": "我", "conversation": title, "app": app, "run_id": int(i)})]


def test_the_whole_text_goes_with_the_record(env):
    """删一条：它的全文文件一样删；别的记录的全文还在、还打得开。以后原样再送来，也补删。"""
    gone, stays = (cut(env, "screen.document", x, t, {"app": APP, "body": w * 50}) for x, t, w in (("d1", "13:00:00", "kd7 全文"), ("d2", "14:00:00", "留下的全文")))
    env.w.upload([gone, stays])
    env.project()
    assert left(env)
    rep = wipe(env, "13:00", "13:10", "mac:screen")
    assert rep["files"]["count"] == 1 and left(env) == {} and not env.ctx.blobs.has(whole_file(gone))
    again = cut(env, "screen.document", "d1", "13:00:00", {"app": APP, "body": "kd7 全文" * 50})
    assert env.w.upload([again])["refused"] == 1
    restart(env)
    assert left(env) == {} and alive(env) == ["d2"] and everywhere(env, ["留下的全文"], env.ctx.blobs.root)
    assert env.ctx.blobs.has(whole_file(stays))


@pytest.mark.parametrize("scope", [{"app": APP}, {"app": APP, "title": TITLE}], ids=["按App", "按对话"])
def test_picked_by_what_was_cut_off(env, scope):
    """条件里说的 App、标题正好在截掉的那一半：照全文认。开头一样的别的 App、别的对话不动。"""
    other = {"app": APP + " Two"} if "title" not in scope else {"app": APP, "title": "很长很长的一个对话标题 别的"}
    env.w.upload([*screenful(env, "13:00:00", "1", APP, TITLE), *screenful(env, "13:01:00", "2", other["app"], other.get("title", TITLE))])
    env.project()
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, Scope(**scope), env.ctx.blobs))
    assert rep["records"] == {"screen.conversation": 1, "screen.frame": 1, "screen.message": 1, "screen.semantic_run": 1, "screen.ui_event": 1}
    erase.execute(env.pool, env.ctx.blobs, Scope(**scope), by="测试", screenpipe=None)
    assert alive(env) == sorted([f"monitor_3-{ms(D + '13:01:00')}", "event-2", "run-2", "conversation-2", "message-2"])
    late = screenful(env, "13:02:00", "3", APP, TITLE)                            # 晚到的，收的时候也照全文认
    assert env.w.upload(late)["refused"] == len(late)
    assert not any(env.ctx.blobs.has(whole_file(r)) for r in late)


def test_an_image_rule_keeps_the_whole_text(env):
    """只删图：帧的图删掉，它的全文文件是字，留着；没有图、只有全文文件的帧不算有图。App 名截短了也认得。"""
    image = {"sha256": env.w.put_blob(jpeg("red"), "image/jpeg"), "role": "original", "mime": "image/jpeg"}
    shown, bare = (cut(env, "screen.frame", f"monitor_3-{ms(D + t)}", t, {"app": APP, "window": "窗口", "text": f"留下的字 {t}" * 50, "display": "monitor_3"}, blobs=b)
                   for t, b in (("13:00:00", [image]), ("13:05:00", [])))
    env.w.upload([shown, bare])
    env.project()
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(rules=[Rule(APP, 0)]), by="测试", screenpipe=None)
    assert (rep["frames"], rep["images"], rep["files"]["count"]) == (1, 1, 1)
    assert not env.ctx.blobs.has(blob_key(image["sha256"])) and all(env.ctx.blobs.has(whole_file(r)) for r in (shown, bare))
    assert env.scalar("SELECT count(*) FROM record_blobs WHERE role = 'payload'") == 2 and len(alive(env)) == 2


def parts() -> list[dict]:
    """一次解析分成的三条：前两条各带着对话（上一级）和自己那些消息，第三条是同一次解析里不挂在对话下面的条目。"""
    conv = {"item": "conv", "kind": "conversation", "local_id": 0, "parent_local_id": None}
    base = {"id": 7, "app": APP, "input_fingerprint": "run", "note": "kd7run"}
    cuts = [[conv, {"item": "m1", "kind": "message", "local_id": 1, "parent_local_id": 0}], [conv, {"item": "m2", "kind": "message", "local_id": 2, "parent_local_id": 0}],
            [{"item": "draft", "kind": "document", "local_id": 3, "parent_local_id": None}]]
    return [{"source": "mac:screen", "kind": "screen.semantic_run", "ext_id": "run" + (f"|{n}" if n > 1 else ""), "t_event_ms": ms(D + "13:00:00"),
             "payload": {**base, "items": items, "part": n, "parts": len(cuts)}} for n, items in enumerate(cuts, 1)]


def test_every_part_of_a_split_run_goes(env):
    """一次解析分成几条：删这个对话，每一条、每一条里的条目都删；删完以后晚到的那几条也一样。别的解析不动。"""
    item = lambda x, kind, **p: {"source": "mac:screen", "kind": kind, "ext_id": x, "t_event_ms": ms(D + "13:00:00"), "payload": {"app": APP, "run_id": 7, **p}}      # noqa: E731
    items = [item("conv", "screen.conversation", title=TITLE), item("m1", "screen.message", body="kd7one", actor="我", conversation=TITLE),
             item("m2", "screen.message", body="kd7two", actor="我", conversation=TITLE), item("draft", "screen.document", body="kd7draft")]
    other = {"source": "mac:screen", "kind": "screen.semantic_run", "ext_id": "run2", "t_event_ms": ms(D + "13:05:00"), "payload": {"id": 8, "app": APP, "items": []}}
    first, second, third = parts()
    env.w.upload([first, third, *items, other])
    env.project()
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(app=APP, title=TITLE), by="测试", screenpipe=None)
    assert rep["records"]["screen.semantic_run"] == 2 and alive(env) == ["run2"]
    assert env.w.upload([second])["refused"] == 1 and env.w.upload([{**third, "ext_id": "run|4"}])["refused"] == 1
    restart(env)
    assert alive(env) == ["run2"]
    assert everywhere(env, ["kd7"], *folders(env)) == {"erase_scopes.title": 1}         # 标题留到晚到的都到了才清（clear_titles，docs/删除.md）
