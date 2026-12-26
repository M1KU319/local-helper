"""总账和用户手改的文件两头同步（secretary/memory.py、handfile.py，docs/秘书后台.md「它记住什么」）：断在每一步、编辑器里开着旧的一份、
两边都改、抄成两行、挪节、改编号、删版次行。真的数据库、真的文件；话、名字全是编的。"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

import pytest

from local_helper import erase, handfile
from local_helper.secretary import FACT, HABIT, corrections, ledger, memory

APP = {"by": "app", "device_id": "dev_test"}


class Crash(Exception):
    """断电。"""


class Memo:
    """记忆的两个文件和总账。say：程序从他的话里记下一条（remember.py 的走法：读回、写总账、写文件）。"""

    def __init__(self, env, tmp_path: Path):
        self.env, self.about, self.habits = env, tmp_path / "关于我.md", tmp_path / "我的习惯.md"
        self.told: list[tuple[str, str]] = []
        self.files = memory.Files(env.pool, env.ctx.blobs, 1 << 22, self.about, self.habits, tell=lambda *a: self.told.append(a))

    def say(self, line: str, section: str | None = "其他", kind: str = FACT) -> str:
        t = ledger.now_ms()
        with memory.locked(self.env.pool) as conn:
            memory.pull(self.files, conn)
            with conn.transaction():
                mid = memory.Ids(conn)(kind)
                said = {"by": "said", "conversation_id": "c1", "turn": 1, "message_id": "m1"}
                memory.append(self.files, conn, [memory.new(kind, mid, line, section, [], said, None, said, t)])
            memory.push(self.files, conn)
        return mid

    def edit(self, mid: str, line: str | None) -> dict:
        """他在 App 那一页改一句、去掉（None），那一页是刚刷新过的。"""
        return memory.edit(self.files, mid, line, APP, self.heads()[mid]["line"])

    def sync(self) -> None:
        memory.sync(self.files)

    def heads(self) -> dict[str, dict]:
        with self.env.pool.connection() as conn:
            return {e["id"]: e for e in memory.heads(conn)}

    def lines(self) -> dict[str, str]:
        """在用的：编号 → 那一句。"""
        return {i: e["line"] for i, e in self.heads().items() if e["status"] == "active"}

    def in_file(self, path: Path | None = None) -> dict[str, str]:
        return {i: b for _, b, i in memory.parse((path or self.about).read_text())}

    def versions(self) -> int:
        return self.env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.fact', 'chat.habit') AND erased_by IS NULL")

    def corrections(self) -> list[tuple[str, str, str]]:
        with self.env.pool.connection() as conn:
            return sorted((r["payload"]["target"]["id"], r["payload"]["action"], r["payload"]["status"]) for r in corrections.heads(conn))

    def save(self, text: str, path: Path | None = None) -> None:
        """他在编辑器里存盘。"""
        (path or self.about).write_text(text)

    def settled(self, lines: dict[str, str], versions: int, changed: list = ()) -> None:
        """再同步两遍：在用的就是这几条，文件和总账一样，没有多写一版，没有多出来的更正。"""
        for _ in range(2):
            self.sync()
            assert self.lines() == lines
            assert {**self.in_file(), **self.in_file(self.habits)} == lines
            assert self.versions() == versions and self.corrections() == sorted(changed)


@pytest.fixture()
def memo(env, tmp_path) -> Memo:
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO devices (device_id,name,platform,sign_pub) VALUES (%s,'fixture','iOS',%s)",
                     (APP["device_id"], bytes(65)))
    return Memo(env, tmp_path)


# ───────────── 断在每一步 ─────────────

HIS = ("关于我.md", "我的习惯.md")


def breaks_at(monkeypatch, step: str):
    """下一次写这两个文件断在这一步（总账、文件库照常写），返回一个函数：修好（断过以后重新起来）。"""
    replace, opened, wrote = os.replace, Path.open, Path.write_text

    def temp(path: Path) -> bool:
        return path.name.startswith(".") and any(x in path.name for x in HIS)

    def swapped(src, dst, **k):
        if Path(dst).name not in HIS:
            return replace(src, dst, **k)
        if step == "换文件时":
            raise OSError("磁盘满了")
        replace(src, dst, **k)
        raise Crash(step)

    def open_(self, *a, **k):
        if temp(self):
            raise Crash(step)
        return opened(self, *a, **k)

    def write_text(self, *a, **k):
        if temp(self):
            raise Crash(step)
        return wrote(self, *a, **k)
    if step == "写临时文件时":
        monkeypatch.setattr(Path, "open", open_)
        monkeypatch.setattr(Path, "write_text", write_text)
    else:
        monkeypatch.setattr(os, "replace", swapped)
    return monkeypatch.undo


STEPS = ("写临时文件时", "换文件时", "换完文件以后")


@pytest.mark.parametrize("step", STEPS)
def test_a_fact_whose_file_was_not_written_is_not_deleted(memo, monkeypatch, step):
    """记下一条，总账提交了、文件没写成（或写成了、后面没记上）：下次同步不当成他删的，补进文件。"""
    memo.say("妈妈叫王芳", "家人和朋友")
    mend = breaks_at(monkeypatch, step)
    with pytest.raises((Crash, OSError)):
        memo.say("对花生过敏", "健康")
    mend()
    memo.settled({"f1": "妈妈叫王芳", "f2": "对花生过敏"}, 2)


@pytest.mark.parametrize("step", STEPS)
def test_a_change_in_the_app_survives_a_failed_write(memo, monkeypatch, step):
    """App 里改一句、去掉一条、写回一条，文件没写成：旧的文件不能盖回去。"""
    for x in ("妈妈叫王芳", "住在曼城", "对花生过敏"):
        memo.say(x)
    memo.edit("f3", None)                         # f3 先去掉
    n, had = memo.versions(), memo.corrections()
    for mid, line in (("f1", "妈妈叫王芳，住在伦敦"), ("f2", None), ("f3", "对花生过敏")):
        mend = breaks_at(monkeypatch, step)
        with pytest.raises((Crash, OSError)):
            memo.edit(mid, line)
        mend()
    want = sorted([("f1", "edit", "done"), ("f2", "remove", "done"), ("f3", "remove", "undone")])
    assert [x for x in had] == [("f3", "remove", "done")]
    memo.settled({"f1": "妈妈叫王芳，住在伦敦", "f3": "对花生过敏"}, n + 3, want)


@pytest.mark.parametrize("step", STEPS)
def test_what_he_did_in_the_file_is_read_once(memo, monkeypatch, step):
    """他改一行、删一行、加一行（没编号），读回提交了、文件没重写成：再同步不多建一条、不多一条更正。断开以后在 App 里又改了他那几行：
    以后来的为准，断开时的旧文件不盖回去。"""
    for x in ("妈妈叫王芳", "住在曼城"):
        memo.say(x)
    memo.save(memo.about.read_text().replace("妈妈叫王芳", "妈妈叫王方").replace("- 住在曼城 ^f2\n", "- 左脚穿 43 码\n"))
    mend = breaks_at(monkeypatch, step)
    with pytest.raises((Crash, OSError)):
        memo.sync()
    mend()
    done = [("f1", "edit", "done"), ("f2", "remove", "done")]
    if step != "换完文件以后":
        assert memo.lines() == {"f1": "妈妈叫王方", "f3": "左脚穿 43 码"} and "^f3" not in memo.about.read_text()
        for mid, line in (("f1", "妈妈叫王芬"), ("f3", "左脚穿 44 码")):
            mend = breaks_at(monkeypatch, step)
            with pytest.raises((Crash, OSError)):
                memo.edit(mid, line)
            mend()
        memo.settled({"f1": "妈妈叫王芬", "f3": "左脚穿 44 码"}, 7, done)
    else:
        memo.settled({"f1": "妈妈叫王方", "f3": "左脚穿 43 码"}, 5, done)


def test_he_changes_it_back_after_a_failed_write(memo, monkeypatch):
    """他改了一行、删了一行、加了一行，读回了、文件没重写成；他又改回去、写回来：照他最后写的。加的那一行程序还没写出去过，
    少了分不清是他删的，还是另一个编辑器里没有：留着，写回文件；文件里有了再删，就是删了。"""
    for x in ("妈妈叫王芳", "住在曼城"):
        memo.say(x)
    before = memo.about.read_text()
    memo.save(before.replace("妈妈叫王芳", "妈妈叫王方").replace("- 住在曼城 ^f2\n", "- 猫叫咪咪\n"))
    mend = breaks_at(monkeypatch, "换文件时")
    with pytest.raises(OSError):
        memo.sync()
    mend()
    assert memo.lines() == {"f1": "妈妈叫王方", "f3": "猫叫咪咪"}
    memo.save(before)
    memo.sync()
    assert memo.lines() == memo.in_file() == {"f1": "妈妈叫王芳", "f2": "住在曼城", "f3": "猫叫咪咪"}
    memo.save(memo.about.read_text().replace("- 猫叫咪咪 ^f3\n", ""))
    memo.sync()
    assert memo.lines() == {"f1": "妈妈叫王芳", "f2": "住在曼城"}


# ───────────── 编辑器里开着旧的一份 ─────────────

def test_an_old_buffer_does_not_delete_what_came_later(memo):
    """他开着旧的一份：程序加了一条、App 里改了一条、去掉了一条；他改了一处存盘。他改的在，程序加的在，没碰的照总账。"""
    for x in ("妈妈叫王芳", "住在曼城", "对花生过敏", "左脚穿 43 码"):
        memo.say(x)
    old = memo.about.read_text()
    memo.say("猫叫咪咪", "其他")
    memo.edit("f2", "住在伦敦")
    memo.edit("f3", None)
    n = memo.versions()
    memo.save(old.replace("妈妈叫王芳", "妈妈叫王方").replace("- 左脚穿 43 码 ^f4\n", "- 左脚穿 43 码 ^f4\n- 右脚也是\n"))
    memo.settled({"f1": "妈妈叫王方", "f2": "住在伦敦", "f4": "左脚穿 43 码", "f5": "猫叫咪咪", "f6": "右脚也是"}, n + 2,
                 [("f1", "edit", "done"), ("f2", "edit", "done"), ("f3", "remove", "done")])


def test_the_same_old_buffer_saved_again_and_again(memo):
    """编辑器不重新读盘：同一份旧的里他接着改、接着存。没编号的那一行每次都是同一条，后来的不丢。"""
    memo.say("妈妈叫王芳")
    buf = memo.about.read_text().replace("- 妈妈叫王芳 ^f1\n", "- 妈妈叫王芳 ^f1\n- 猫叫咪咪\n")
    memo.save(buf)
    memo.sync()
    memo.say("对花生过敏")
    memo.save(buf.replace("妈妈叫王芳", "妈妈叫王方"))
    memo.sync()
    assert memo.lines() == {"f1": "妈妈叫王方", "f2": "猫叫咪咪", "f3": "对花生过敏"}
    memo.edit("f2", "猫叫咪咪，三岁")
    memo.edit("f1", "妈妈叫王芬")
    n = memo.versions()
    memo.save(buf.replace("妈妈叫王芳", "妈妈叫王方") + "\n- 狗叫旺财\n")
    memo.settled({"f1": "妈妈叫王芬", "f2": "猫叫咪咪，三岁", "f3": "对花生过敏", "f4": "狗叫旺财"}, n + 1,
                 [("f1", "edit", "done")])


def test_both_changed_the_same_line(memo):
    """两边都改了同一条：以他手改的为准，另一头的留在历史里。他删的是旧的那句，后来说了新的：新的留着。"""
    for x in ("住在曼城", "妈妈叫王芳"):
        memo.say(x)
    old = memo.about.read_text()
    memo.edit("f1", "住在伦敦")
    memo.edit("f2", "妈妈叫王芬")
    memo.save(old.replace("住在曼城", "住在利兹").replace("- 妈妈叫王芳 ^f2\n", ""))
    memo.sync()
    assert memo.lines() == {"f1": "住在利兹", "f2": "妈妈叫王芬"}
    assert memo.env.scalar("SELECT json_agg(payload->>'line' ORDER BY seq) FROM records WHERE ext_id = 'f1'") == ["住在曼城", "住在伦敦", "住在利兹"]


def test_two_editors_from_the_same_version(memo):
    """两个编辑器开着同一版，各改各的：后存的那份里没有先存的那份加的一行，不算他删的，写回文件；写出去的那一版里有、后存的里没有的，才是他删的。"""
    for x in ("妈妈叫王芳", "住在曼城"):
        memo.say(x)
    base = memo.about.read_text()
    memo.save(base.replace("- 妈妈叫王芳 ^f1\n", "- 妈妈叫王芳 ^f1\n- 猫叫咪咪\n"))
    memo.sync()
    memo.save(base.replace("- 住在曼城 ^f2\n", "- 狗叫旺财\n"))
    memo.settled({"f1": "妈妈叫王芳", "f3": "猫叫咪咪", "f4": "狗叫旺财"}, 5, [("f2", "remove", "done")])
    memo.save(memo.about.read_text().replace("- 猫叫咪咪 ^f3\n", ""))
    memo.settled({"f1": "妈妈叫王芳", "f4": "狗叫旺财"}, 6, [("f2", "remove", "done")])


def test_an_old_buffer_edits_a_line_that_was_dropped(memo):
    """App 里去掉了一条，旧的一份里他改了那一行的字：以他手改的为准，回到在用。只是还留着那一行：照旧不在用。"""
    for x in ("住在曼城", "妈妈叫王芳"):
        memo.say(x)
    old = memo.about.read_text()
    memo.edit("f1", None)
    memo.edit("f2", None)
    memo.save(old.replace("住在曼城", "住在利兹"))
    memo.sync()
    assert memo.lines() == {"f1": "住在利兹"}


def test_he_saves_while_the_file_is_being_written(memo, monkeypatch):
    """程序读完、正要换文件，他存了盘：从头再来，他那一下不丢。"""
    memo.say("妈妈叫王芳")
    render, did = memory.render, []

    def saves(kind, entries, *more):                                  # 读完了、还没换文件的时候他存盘
        out = render(kind, entries, *more)
        if kind == FACT and not did:
            did.append(1)
            memo.save(memo.about.read_text() + "- 猫叫咪咪\n")
        return out
    with monkeypatch.context() as m:
        m.setattr(memory, "render", saves)
        memo.say("对花生过敏")
    memo.settled({"f1": "妈妈叫王芳", "f2": "对花生过敏", "f3": "猫叫咪咪"}, 3)


def test_half_saved_file_is_not_read_as_deletions(memo):
    """编辑器存盘是先清空再写：读到空的、半截的，等它写完再算。"""
    for x in ("妈妈叫王芳", "住在曼城"):
        memo.say(x)
    text = memo.about.read_text().replace("住在曼城", "住在伦敦")
    time.sleep(0.1)

    def editor():
        with memo.about.open("w") as f:
            f.write(text[:40])
            f.flush()
            time.sleep(0.03)
            f.write(text[40:])
    t = threading.Thread(target=editor)
    t.start()
    time.sleep(0.01)
    memo.sync()
    t.join()
    memo.settled({"f1": "妈妈叫王芳", "f2": "住在伦敦"}, 3, [("f2", "edit", "done")])


# ───────────── 抄、挪、改编号、删版次行 ─────────────

def test_copied_moved_and_renumbered_lines(memo):
    """抄成两行：一字不差的还是一条；抄了改了其中一行：原来那条不动，改了的是新的一条。挪到别的节：换节，不重建。编号删了、改错了、
    两行的编号对调了：照字认，还是原来那几条。"""
    for x in ("妈妈叫王芳", "住在曼城", "对花生过敏"):
        memo.say(x)
    text = memo.about.read_text()
    memo.save(text.replace("- 妈妈叫王芳 ^f1\n", "- 妈妈叫王芳 ^f1\n- 妈妈叫王芳 ^f1\n- 妈妈叫王芳\n"))
    memo.settled({"f1": "妈妈叫王芳", "f2": "住在曼城", "f3": "对花生过敏"}, 3)
    memo.save(memo.about.read_text().replace("- 妈妈叫王芳 ^f1\n", "- 爸爸叫李建 ^f1\n- 妈妈叫王芳 ^f1\n"))
    memo.settled({"f1": "妈妈叫王芳", "f2": "住在曼城", "f3": "对花生过敏", "f4": "爸爸叫李建"}, 4)
    memo.save(memo.about.read_text().replace("- 住在曼城 ^f2\n", "").replace("## 住处和联系方式\n", "## 住处和联系方式\n\n- 住在曼城 ^f2\n"))
    memo.settled({"f1": "妈妈叫王芳", "f2": "住在曼城", "f3": "对花生过敏", "f4": "爸爸叫李建"}, 5)
    assert memo.heads()["f2"]["section"] == "住处和联系方式"
    memo.save(memo.about.read_text().replace("王芳 ^f1", "王芳").replace("曼城 ^f2", "曼城 ^f77").replace("过敏 ^f3", "过敏 ^f0")
              .replace("李建 ^f4", "李建 ^f3").replace("过敏 ^f0", "过敏 ^f4"))
    memo.settled({"f1": "妈妈叫王芳", "f2": "住在曼城", "f3": "对花生过敏", "f4": "爸爸叫李建"}, 5)


def test_the_version_line(memo):
    """末尾有一行版次，没改动不重写、不涨版次。他删了这一行：补回去；同时改的、加的都算，少了的不算他删的，补回去、说一声；
    有了版次再删一次，就是删了。在这一行后面接着写、直接打在它后面：照收。"""
    for x in ("妈妈叫王芳", "住在曼城"):
        memo.say(x)
    text = memo.about.read_text()
    (v,) = re.findall(r"\n%% 第 ([0-9]+) 版 %%\n$", text)
    memo.sync()
    assert memo.about.read_text() == text
    bare = text.replace(f"%% 第 {v} 版 %%\n", "")
    memo.save(bare)
    memo.settled({"f1": "妈妈叫王芳", "f2": "住在曼城"}, 2)
    assert memo.about.read_text() == text.replace(f"第 {v} 版", f"第 {int(v) + 1} 版") and memo.told == []
    memo.save(bare.replace("- 住在曼城 ^f2\n", "- 猫叫咪咪\n").replace("王芳", "王方"))
    memo.settled({"f1": "妈妈叫王方", "f2": "住在曼城", "f3": "猫叫咪咪"}, 4, [("f1", "edit", "done")])
    assert [k for k, _ in memo.told] == ["memory_restored:fact"] and "1 条我补回去了" in memo.told[0][1]
    memo.save(memo.about.read_text().replace("- 住在曼城 ^f2\n", ""))
    memo.settled({"f1": "妈妈叫王方", "f3": "猫叫咪咪"}, 5, [("f1", "edit", "done"), ("f2", "remove", "done")])
    assert len(memo.told) == 1
    memo.save(memo.about.read_text().rstrip("\n") + " 左脚穿 43 码\n- 对花生过敏\n")
    memo.settled({"f1": "妈妈叫王方", "f3": "猫叫咪咪", "f4": "左脚穿 43 码", "f5": "对花生过敏"}, 7,
                 [("f1", "edit", "done"), ("f2", "remove", "done")])


def test_a_buffer_without_the_version_line(memo):
    """他删了版次行，编辑器里一直开着没有这一行的那份：程序后来加的，存盘时也不当成他删的。"""
    memo.say("妈妈叫王芳")
    buf = re.sub(r"%%.*%%\n", "", memo.about.read_text())
    memo.save(buf)
    memo.sync()
    memo.say("对花生过敏")
    memo.save(buf.replace("王芳", "王方"))
    memo.settled({"f1": "妈妈叫王方", "f2": "对花生过敏"}, 3, [("f1", "edit", "done")])


FOUR = {"f1": "妈妈叫王芳", "f2": "住在曼城", "f3": "对花生过敏", "f4": "左脚穿 43 码"}


def test_a_file_cut_anywhere_loses_nothing(memo):
    """存到一半断了（断电、磁盘满了）：断在哪一个字节，一条都不少，也不把半行、半个标题、半行版次当成他写的。"""
    for line, section in zip(FOUR.values(), ("家人和朋友", "住处和联系方式", "健康", "其他")):
        memo.say(line, section)
    whole = memo.about.read_bytes()
    for cut in range(len(whole)):
        memo.about.write_bytes(whole[:cut])
        memo.sync()
        assert (memo.lines(), memo.versions(), memo.corrections()) == (FOUR, 4, []), whole[:cut].decode(errors="replace")[-30:]
        assert handfile.bare(memo.about.read_text()) == handfile.bare(whole.decode())
    assert {k for k, _ in memo.told} == {"memory_restored:fact"} and "4 条我补回去了" in memo.told[0][1]


@pytest.mark.parametrize("left", ["", "\n", "\n \n\t\n\n", "\ufeff"])
def test_an_emptied_file_loses_nothing(memo, left):
    """文件空了、只剩空行：都补回去，说一声。整个文件不在了：重写一份。"""
    for line in FOUR.values():
        memo.say(line)
    memo.save(left)
    memo.settled(FOUR, 4)
    assert len(memo.told) == 1 and "关于我.md" in memo.told[0][1] and "4 条" in memo.told[0][1]
    memo.about.unlink()
    memo.settled(FOUR, 4)


def test_a_cut_file_keeps_what_he_wrote(memo):
    """他改了一行、加了一行，存到一半断了：断点以前他写的照收。像是另一条的前一截、但那一条就在文件里的：是他写的，不是断的。"""
    for line in FOUR.values():
        memo.say(line)
    text = memo.about.read_text().replace("王芳", "王方").replace("- 住在曼城", "- 猫叫咪咪\n- 住在曼城")
    memo.save(text[:text.index("花生")])
    want = {**FOUR, "f1": "妈妈叫王方", "f5": "猫叫咪咪"}
    memo.settled(want, 6, [("f1", "edit", "done")])
    memo.save(handfile.bare(memo.about.read_text()).rstrip() + "\n- 住在")
    memo.settled({**want, "f6": "住在"}, 7, [("f1", "edit", "done")])


def test_the_first_time_with_an_old_buffer_open(memo):
    """头一次用上版次：文件是没有版次的空模板，表是空的。他开着这一份；程序记下一条；他在旧的一份里加了一行存盘。"""
    memo.save(memory.render(FACT, []))
    old = memo.about.read_text()
    memo.sync()
    memo.say("妈妈叫王芳")
    memo.save(old + "\n- 猫叫咪咪\n")
    memo.settled({"f1": "妈妈叫王芳", "f2": "猫叫咪咪"}, 2)


def test_the_first_write_broke_then_he_wrote_the_file(memo, monkeypatch):
    """头一次写文件就断了，他自己建了这个文件、写了一行：照收；以后每一次同步都好好的。"""
    mend = breaks_at(monkeypatch, "写临时文件时")
    with pytest.raises(Crash):
        memo.say("妈妈叫王芳")
    mend()
    memo.save("- 猫叫咪咪\n")
    memo.settled({"f1": "妈妈叫王芳", "f2": "猫叫咪咪"}, 2)


def test_an_old_buffer_without_the_version_line_against_the_app(memo):
    """他开着没有版次的旧的一份。App 里改了一条、去掉一条，程序新记一条；他在旧的一份里加了一行、改了一行存盘：App 里做的都在，
    他改的、加的也在。没编号的那一行（他先前写的，App 里又改过）还是那一条。"""
    for line in FOUR.values():
        memo.say(line)
    buf = handfile.bare(memo.about.read_text()).rstrip() + "\n- 猫叫咪咪\n"
    memo.save(buf)
    memo.sync()
    memo.edit("f1", "妈妈叫王芬")
    memo.edit("f2", None)
    memo.edit("f5", "猫叫咪咪，三岁")
    memo.say("狗叫旺财")
    n, had = memo.versions(), memo.corrections()
    memo.save(buf.replace("43 码", "44 码") + "- 骑车上班\n")
    memo.settled({"f1": "妈妈叫王芬", "f3": "对花生过敏", "f4": "左脚穿 44 码", "f5": "猫叫咪咪，三岁", "f6": "狗叫旺财", "f7": "骑车上班"},
                 n + 2, [*had, ("f4", "edit", "done")])


def test_an_old_buffer_of_one_line(memo):
    """记着的只有一条，旧的一份没有版次、那一行还是老样子：App 里改的不盖回去。"""
    memo.say("妈妈叫王芳")
    buf = handfile.bare(memo.about.read_text()).rstrip() + "\n"
    memo.save(buf)
    memo.sync()
    memo.edit("f1", "妈妈叫王芬")
    memo.save(buf + "- 猫叫咪咪\n")
    memo.settled({"f1": "妈妈叫王芬", "f2": "猫叫咪咪"}, 3, [("f1", "edit", "done")])


def test_hash_lines_and_headings(memo):
    """井号后面没空一格的是一句话。他新加的标题下面还没写：重写以后还在，写了就归到那一节；还没写名字的标题不算。"""
    memo.say("妈妈叫王芳")
    memo.save(memo.about.read_text().replace("## 其他", "#血压 上次 140\n\n## 宠物\n\n##\n\n## 其他"))
    memo.settled({"f1": "妈妈叫王芳", "f2": "#血压 上次 140"}, 2)
    memo.say("对花生过敏", "健康")
    text = memo.about.read_text()
    assert text.count("## 宠物\n") == 1 and "\n##\n" not in text
    memo.save(text.replace("## 宠物\n", "## 宠物\n\n- 猫叫咪咪\n"))
    memo.sync()
    assert memo.heads()["f4"]["section"] == "宠物" and memo.about.read_text().count("## 宠物\n") == 1
    memo.save(memo.habits.read_text() + "\n## 写东西\n", memo.habits)
    memo.sync()
    assert "\n## 写东西\n" in memo.habits.read_text()


# ───────────── 行尾的编号、缩进的小项、文档属性 ─────────────

READ = [                                          # 他写的一行 → （那一句，编号）
    ("- 妈妈叫王芳 ^f1", ("妈妈叫王芳", "f1")),
    ("- 妈妈叫王芳 ^f1，生日 3 月 5 日", ("妈妈叫王芳，生日 3 月 5 日", "f1")),
    ("- 妈妈叫王芳 ^f1 生日 3 月 5 日", ("妈妈叫王芳 生日 3 月 5 日", "f1")),
    ("- 妈妈叫王芳^f1", ("妈妈叫王芳", "f1")),
    ("- ^f12 妈妈叫王芳", ("妈妈叫王芳", "f12")),
    ("- 妈妈叫王芳 ^f1 ^f2", ("妈妈叫王芳", "f1")),
    ("- 妈妈叫王芳 ^f1，对花生过敏 ^f2。", ("妈妈叫王芳，对花生过敏。", "f1")),
    ("- 邮件都用英文回 ^h3", ("邮件都用英文回", "h3")),
    ("- 公式是 a ^2", ("公式是 a ^2", None)),            # 下面几样是他的字
    ("- 小名 ^mimi", ("小名 ^mimi", None)),
    ("- 笑脸 ^-^", ("笑脸 ^-^", None)),
    ("- 记在这一段 ^f3a91c", ("记在这一段 ^f3a91c", None)),    # Obsidian 自己给一段发的编号
    ("- 见 [[关于我#^f2]]", ("见 [[关于我#^f2]]", None)),       # 指到一段的链接
]


@pytest.mark.parametrize("raw,want", READ)
def test_where_a_number_is(raw, want):
    """编号在行里哪儿都认，去掉它剩下的接起来；两个的照第一个；不是「f、h 加数字」的是他的字。"""
    assert [(b, i) for _, b, i in memory.parse(raw)] == [want]


@pytest.mark.parametrize("kind", [FACT, HABIT])
def test_typing_after_the_number_changes_that_line(memo, kind):
    """光标在编号后面接着写：是改这一条，不是去掉旧的、新建一条。"""
    mid, path = memo.say("邮件都用英文回", None if kind == HABIT else "其他", kind), memo.habits if kind == HABIT else memo.about
    memo.save(path.read_text().replace(f"邮件都用英文回 ^{mid}", f"邮件都用英文回 ^{mid}，抄送我"), path)
    memo.settled({mid: "邮件都用英文回，抄送我"}, 2, [(mid, "edit", "done")])


def test_a_line_that_mentions_a_number(memo):
    """记下的一句里带着编号的写法：文件里不写它，不会认成别的那一条。"""
    memo.say("妈妈叫王芳")
    memo.say("和 ^f1 说的是一个人")
    memory.add(memo.files, FACT, "住在曼城 ^f1", APP)
    want = {"f1": "妈妈叫王芳", "f2": "和 ^f1 说的是一个人", "f3": "住在曼城 ^f1"}
    for _ in range(2):
        memo.sync()
        assert (memo.lines(), memo.versions(), memo.corrections()) == (want, 3, [])
        assert memo.in_file() == {"f1": "妈妈叫王芳", "f2": "和 说的是一个人", "f3": "住在曼城"}


NESTED = [                                        # 他写的几行 → 读成哪几条
    ("- 妈妈叫王芳\n    - 生日 3 月 5 日\n    - 对花生过敏\n- 住在曼城", ["妈妈叫王芳：生日 3 月 5 日；对花生过敏", "住在曼城"]),
    ("- 妈妈叫王芳\n\t- 生日 3 月 5 日\n\n\t- 对花生过敏", ["妈妈叫王芳：生日 3 月 5 日；对花生过敏"]),
    ("- 家人\n  - 妈妈\n    - 对花生过敏\n  - 爸爸\n    - 对海鲜过敏", ["家人：妈妈：对花生过敏；爸爸：对海鲜过敏"]),
    ("- 妈妈叫王芳，\n  生日 3 月 5 日。\n  - 对花生过敏", ["妈妈叫王芳，生日 3 月 5 日。对花生过敏"]),
    ("- 过敏：\n  - 花生", ["过敏：花生"]),
    ("- \n  - 对花生过敏", ["对花生过敏"]),
    ("  - 妈妈叫王芳\n  - 住在曼城", ["妈妈叫王芳", "住在曼城"]),            # 整个列表缩进两格：还是各一条
    ("- 妈妈叫王芳\n - 住在曼城", ["妈妈叫王芳", "住在曼城"]),               # 错开一格：不是小项
    ("妈妈叫王芳\n　　住在曼城", ["妈妈叫王芳", "住在曼城"]),                  # 段首空两格（全角）：不是小项
    ("- 妈妈叫王芳\n## 健康\n    - 对花生过敏", ["妈妈叫王芳", "对花生过敏"]),    # 隔着标题：不接到上一节去
]


@pytest.mark.parametrize("text,want", NESTED)
def test_indented_lines_belong_to_the_one_above(text, want):
    assert [b for _, b, _ in memory.parse(text)] == want


def test_a_line_without_a_single_word_is_not_an_entry(memo):
    """分隔线、只有符号的行不记，重写时不留，也不把下面缩进的接过去；有编号的（App 里加的）照样是一条，删得掉。"""
    memo.save("- 妈妈叫王芳\n\n---\n***\n- ——\n  - 对花生过敏\n……\n- 3\n")
    want = {"f1": "妈妈叫王芳", "f2": "对花生过敏", "f3": "3"}
    memo.settled(want, 3)
    assert not any(x in memo.about.read_text() for x in ("---", "***", "——", "……"))
    memory.add(memo.files, FACT, "！！", APP)
    memo.settled({**want, "f4": "！！"}, 4)
    memo.save(memo.about.read_text().replace("- ！！ ^f4\n", ""))
    memo.settled(want, 5)


def test_indented_lines_are_read_once(memo):
    """缩进的小项接到上一条后面：有编号的那条是改了它，没编号的是新的一条。把别的一条缩进来：并进这一条，那一条没了。旧的一份再存一次：不重复。"""
    for x in ("妈妈叫王芳", "对花生过敏"):
        memo.say(x)
    text = memo.about.read_text().replace("- 妈妈叫王芳 ^f1\n- 对花生过敏 ^f2\n",
                                          "- 妈妈叫王芳 ^f1\n    - 生日 3 月 5 日\n    - 对花生过敏 ^f2\n- 猫叫咪咪\n    - 三岁\n")
    memo.save(text)
    want = {"f1": "妈妈叫王芳：生日 3 月 5 日；对花生过敏", "f3": "猫叫咪咪：三岁"}
    changed = [("f1", "edit", "done"), ("f2", "remove", "done")]
    memo.settled(want, 5, changed)
    memo.save(text)
    memo.settled(want, 5, changed)


FRONT = "---\ntags: 秘书\n# 不是标题\n---\n"


def test_the_properties_at_the_top_stay(memo):
    """文件最开头两行 --- 之间的（Obsidian 的文档属性）不当成记住的事，重写时原样留着；他改了照新的，删了就没了。别处的 --- 不是属性。"""
    memo.save(FRONT + "\n## 家人和朋友\n\n- 妈妈叫王芳\n")
    memo.settled({"f1": "妈妈叫王芳"}, 1)
    assert memo.about.read_text().startswith(FRONT + "> 秘书记着") and "## 不是标题" not in memo.about.read_text()
    memo.say("对花生过敏", "健康")
    assert memo.about.read_text().startswith(FRONT + "> 秘书记着")
    memo.save(memo.about.read_text().replace("tags: 秘书", "tags: 家"))
    memo.settled({"f1": "妈妈叫王芳", "f2": "对花生过敏"}, 2)
    text = memo.about.read_text()
    assert text.startswith(FRONT.replace("秘书", "家"))
    whole = text.encode()                                          # 断在哪个字节：属性也补得回，半截的不当成一条
    for cut in range(len(whole)):
        memo.about.write_bytes(whole[:cut])
        memo.sync()
        assert (memo.lines(), memo.versions()) == ({"f1": "妈妈叫王芳", "f2": "对花生过敏"}, 2), whole[:cut].decode(errors="replace")[-30:]
        assert handfile.bare(memo.about.read_text()) == handfile.bare(text)
    memo.save(memo.about.read_text().replace(FRONT.replace("秘书", "家"), ""))
    memo.settled({"f1": "妈妈叫王芳", "f2": "对花生过敏"}, 2)
    assert memo.about.read_text().startswith("> 秘书记着")


def test_a_line_that_looks_like_the_version_line(memo):
    """记下的一句里带着版次的写法：文件里不写它，不会认错版次，也不当成他改的。"""
    memo.say("他说 %% 第 3 版 %% 那本书好看")
    memo.say("住在曼城")
    for _ in range(2):
        memo.sync()
        assert memo.versions() == 2 and memo.corrections() == [] and handfile.versions(memo.about.read_text()) == {2}


def test_an_unreadable_file_stops_only_itself(memo):
    """一个文件不是 UTF-8 的（别的编辑器存的）、夹着 \\0：不去盖它，说一声；App 那一页、另一个文件照常。改好了，他改的读得回。删除命令：报错，不删。"""
    memo.say("妈妈叫王芳")
    memo.say("邮件用英文回", None, HABIT)
    good = memo.about.read_text()
    for bad in (good.encode("gbk"), good.encode() + b"\0\0"):
        memo.told.clear()
        memo.about.write_bytes(bad)
        memo.sync()
        assert memo.about.read_bytes() == bad and [k for k, _ in memo.told][:1] == ["memory_unreadable:fact"]
    assert memory.add(memo.files, FACT, "住在曼城", APP)["id"] == "f2"
    assert memo.edit("h1", "邮件都用英文回")["line"] == "邮件都用英文回"
    assert "邮件都用英文回" in memo.habits.read_text() and memo.about.read_bytes() == bad
    memo.files.tell = None
    with pytest.raises(handfile.Unreadable):
        erase.execute(memo.env.pool, memo.env.ctx.blobs, erase.Scope(memory="f1"), by="测试", screenpipe=None, memory_files=memo.files)
    assert "f1" in memo.lines()
    memo.save(good.replace("王芳", "王方"))
    memo.settled({"f1": "妈妈叫王方", "f2": "住在曼城", "h1": "邮件都用英文回"}, 5, [("f1", "edit", "done"), ("h1", "edit", "done")])


def test_what_was_put_back_elsewhere_is_told_later(memo):
    """8090 读回时补的（它不能说话）：记着，入口下次同步时说，只说一次。"""
    for line in FOUR.values():
        memo.say(line)
    tell, memo.files.tell = memo.files.tell, None
    memo.save("")
    memo.sync()
    memo.files.tell = tell
    memo.settled(FOUR, 4)
    assert len(memo.told) == 1 and "4 条" in memo.told[0][1]


def test_an_unknown_version_deletes_nothing(memo):
    """带的版次表里没有（表清空了、他改了那个数、两份拼在一起）：不推断删除，不拿旧的字盖新的；没编号的新行、总账里从没有过的字照收。"""
    for x in ("妈妈叫王芳", "住在曼城", "对花生过敏"):
        memo.say(x)
    old = memo.about.read_text()
    memo.edit("f2", "住在伦敦")
    n = memo.versions()
    memo.save(re.sub(r"第 [0-9]+ 版", "第 7777 版", old.replace("- 对花生过敏 ^f3\n", "- 猫叫咪咪\n").replace("王芳", "王方")))
    want = {"f1": "妈妈叫王方", "f2": "住在伦敦", "f3": "对花生过敏", "f4": "猫叫咪咪"}
    changed = [("f1", "edit", "done"), ("f2", "edit", "done")]
    memo.settled(want, n + 2, changed)
    memo.save(memo.about.read_text() + "\n" + old.replace("王芳", "王方"))                # 新的一份后面贴了一份旧的
    memo.settled(want, n + 2, changed)


def test_files_from_before_there_were_versions(memo):
    """第一次用上版次：文件没带这一行，表是空的。他刚改的字、刚加的行收下；少了的行分不清是他删的还是没写完的：不删，补回去。"""
    for x in ("妈妈叫王芳", "住在曼城", "对花生过敏"):
        memo.say(x)
    memo.edit("f3", "对花生和虾过敏")
    with memo.env.pool.connection() as conn:
        conn.execute("DELETE FROM memory_exports")
    text = re.sub(r"%%.*%%\n", "", memo.about.read_text())
    memo.save(text.replace("王芳", "王方").replace("- 住在曼城 ^f2\n", "- 猫叫咪咪\n").replace("对花生和虾过敏", "对花生过敏"))
    memo.settled({"f1": "妈妈叫王方", "f2": "住在曼城", "f3": "对花生和虾过敏", "f4": "猫叫咪咪"}, 6,
                 [("f1", "edit", "done"), ("f3", "edit", "done")])


def test_a_line_with_odd_line_breaks_stays_one(memo):
    """一句里夹着换行类的怪字符（U+2028、\\x85、回车）：文件里还是一行，来回一趟不变成两条。"""
    memo.say("住在曼城\u2028二楼\x85左手边\r靠窗\n朝南")
    assert len(memo.in_file()) == 1
    for _ in range(2):
        memo.sync()
        assert list(memo.lines()) == ["f1"] and memo.versions() == 1 and memo.corrections() == []


# ───────────── App 停在旧的一页上 ─────────────

def test_the_app_changes_only_the_line_it_shows(memo):
    """App 改、去掉、撤销时带上他看到的那一句：文件里刚改过、和现在的不一样，不写，把现在的那一条带回去；照现在的再来一次就行。
    同一下点了两次（第一次的回答没收到）：照旧成了，不报错。"""
    memo.say("妈妈叫王芳")
    memo.save(memo.about.read_text().replace("王芳", "王芳，对青霉素过敏"))
    undo = {"by": "undo", "device_id": "dev_test"}
    for act in (lambda seen: memory.edit(memo.files, "f1", "妈妈叫王方", APP, seen), lambda seen: memory.edit(memo.files, "f1", None, APP, seen),
                lambda seen: memory.undo(memo.files, "f1", undo, APP, seen=seen)):
        with pytest.raises(memory.Changed) as e:
            act("妈妈叫王芳")
        assert (e.value.entry["id"], e.value.entry["line"]) == ("f1", "妈妈叫王芳，对青霉素过敏") and "青霉素" not in str(e.value)
        assert memo.lines() == {"f1": "妈妈叫王芳，对青霉素过敏"} and memo.versions() == 2
    for _ in range(2):
        assert memory.edit(memo.files, "f1", "妈妈叫王方，对青霉素过敏", APP, "妈妈叫王芳，对青霉素过敏")["line"] == "妈妈叫王方，对青霉素过敏"
    for _ in range(2):
        assert memory.edit(memo.files, "f1", None, APP, "妈妈叫王方，对青霉素过敏")["status"] == "removed"
    assert memo.versions() == 4
    assert memory.edit(memo.files, "f1", "妈妈叫王方，对青霉素过敏", APP, "妈妈叫王方，对青霉素过敏")["status"] == "active"       # 撤回
    for _ in range(2):
        assert memory.undo(memo.files, "f1", undo, APP, seen="妈妈叫王方，对青霉素过敏")[0]["status"] == "removed"


# ───────────── 删除 ─────────────

def test_words_on_an_erased_number_are_told(memo):
    """他开着旧的一份，里面有一条已经彻底删了：他在那一行上写的分不清是不是删掉的那句，不收，告诉他是哪个文件、哪个编号、怎么留下，不引那一行的字。
    原样再存一次也说；不能说话的（8090）读回时，记着，入口下次说一次。那一行和在用的一字不差：没丢，不说。"""
    for x in ("住在港口路", "妈妈叫王芳"):
        memo.say(x)
    old = memo.about.read_text()
    erase.execute(memo.env.pool, memo.env.ctx.blobs, erase.Scope(memory="f1"), by="测试", screenpipe=None, memory_files=memo.files)
    n = memo.versions()
    assert memo.env.scalar("SELECT array_agg(version) FROM memory_exports WHERE kind = 'chat.fact' AND placed AND version ="
                           " (SELECT max(version) FROM memory_exports WHERE kind = 'chat.fact')") == [*handfile.versions(memo.about.read_text())]
    memo.settled({"f2": "妈妈叫王芳"}, n)
    assert memo.told == []                                                        # 删的那一行是程序写的，不是他写的
    memo.save(old.replace("住在港口路", "住在青柠巷 3 号"))
    memo.settled({"f2": "妈妈叫王芳"}, n)
    ((key, text),) = memo.told
    assert key.startswith("memory_untaken:fact") and all(x in text for x in ("关于我.md", " f1 ", "^f1", "再写一遍"))
    tell, memo.files.tell = memo.files.tell, None
    memo.save(old.replace("住在港口路", "住在青柠巷 4 号"))
    memo.sync()
    assert len(memo.told) == 1
    memo.files.tell = tell
    memo.settled({"f2": "妈妈叫王芳"}, n)
    assert len({k for k, _ in memo.told}) == len(memo.told) == 2                  # 一处一个 key：入口同一天同一个 key 只说一次
    memo.save(old.replace("住在港口路", "妈妈叫王芳"))
    memo.settled({"f2": "妈妈叫王芳"}, n)
    assert len(memo.told) == 2 and not any(x in t for _, t in memo.told for x in ("青柠巷", "港口路"))
    assert memo.env.scalar("SELECT count(*) FROM memory_exports m WHERE m::text LIKE '%%青柠巷%%' OR m::text LIKE '%%港口路%%'") == 0
    memo.save(memo.about.read_text().replace("## 其他\n", "## 其他\n\n- 住在青柠巷 3 号\n"))        # 照说的去掉编号再写一遍
    memo.settled({"f2": "妈妈叫王芳", "f3": "住在青柠巷 3 号"}, n + 1)


def test_untaken_words_are_told_once_after_a_failed_write(memo, monkeypatch):
    """没收的那一行，文件重写断在哪一步：下次说到，也只说一次。"""
    for step in STEPS:
        for x in ("住在港口路", "妈妈叫王芳"):
            memo.say(x + step)
        memo.told.clear()
        old, gone = memo.about.read_text(), list(memo.lines())[-2]
        erase.execute(memo.env.pool, memo.env.ctx.blobs, erase.Scope(memory=gone), by="测试", screenpipe=None, memory_files=memo.files)
        memo.save(old.replace("住在港口路" + step, "住在青柠巷"))
        mend = breaks_at(monkeypatch, step)
        with pytest.raises((Crash, OSError)):
            memo.sync()
        mend()
        assert memo.told == []
        for _ in range(3):
            memo.sync()
        assert len(memo.told) == 1 and f"^{gone}" in memo.told[0][1] and "青柠巷" not in str(memo.lines())


@pytest.mark.parametrize("who", ["读回", "App 里改", "App 里去掉", "撤销"])
def test_an_erase_waits_for_a_write_that_has_read(memo, monkeypatch, who):
    """收件时补删不拿记忆的锁：总账已经读了、还没写的时候它来了，等写完再删，删掉的那句不会又写回去一版。"""
    memo.say("妈妈叫王芳")
    memo.say("住在曼城")
    real, jobs = memory.append, []

    def slow(files, conn, recs):
        if recs and not jobs:                        # 删的是他在那个对话里说的那几版，编号不进拒收名单
            jobs.append(threading.Thread(target=erase.execute, args=(memo.env.pool, memo.env.ctx.blobs, erase.Scope(conversation="c1")),
                                         kwargs={"by": "测试", "screenpipe": None}))
            jobs[0].start()
            jobs[0].join(1)
        return real(files, conn, recs)
    monkeypatch.setattr(memory, "append", slow)
    if who == "读回":
        memo.save(re.sub(r"(?m)^- 妈妈叫王芳 .*\n", "", memo.about.read_text()))
        memo.sync()
    elif who == "撤销":
        memory.undo(memo.files, "f1", {"by": "undo", "device_id": "dev_test"}, {"by": "app", "device_id": "dev_test"})
    else:
        memo.edit("f1", "妈妈叫王芳，生日是 3 月 5 日" if who == "App 里改" else None)
    jobs[0].join(20)
    his = ["妈妈叫王芳，生日是 3 月 5 日"] if who == "App 里改" else []              # 他亲手写的那一版是他的，留着
    left = memo.env.scalar("SELECT coalesce(json_agg(payload->>'line'), '[]') FROM records WHERE kind IN ('chat.fact', 'chat.habit') AND erased_by IS NULL")
    assert not jobs[0].is_alive() and left == his
    memo.sync()
    assert list(memo.in_file().values()) == his


def test_erase_clears_the_table(memo):
    """彻底删一条：表里它的编号和摘要也没了；开着的旧的一份再存盘，删掉的不回来，别的照常。"""
    for x in ("妈妈叫王芳", "住在曼城"):
        memo.say(x)
    old = memo.about.read_text()
    erase.execute(memo.env.pool, memo.env.ctx.blobs, erase.Scope(memory="f1"), by="测试", screenpipe=None, memory_files=memo.files)
    assert memo.env.scalar("SELECT count(*) FROM memory_exports WHERE lines::text || coalesce(seen::text, '') LIKE '%%\"f1\"%%'") == 0
    assert memo.env.scalar("SELECT count(*) FROM memory_exports WHERE lines ? 'f2'") > 0
    memo.save(old.replace("住在曼城", "住在伦敦"))
    memo.sync()
    assert memo.lines() == {"f2": "住在伦敦"} and "王芳" not in memo.about.read_text()
    assert memo.env.scalar("SELECT count(*) FROM memory_exports WHERE lines::text || coalesce(seen::text, '') LIKE '%%\"f1\"%%'") == 0


def test_erase_a_line_that_never_got_its_number(memo, monkeypatch):
    """他新写的一行读回了、编号还没写进文件（断了）就彻底删它：删完再读，这一行不会又记成新的一条。"""
    memo.say("妈妈叫王芳")
    memo.save(memo.about.read_text() + "- 住在曼城\n")
    mend = breaks_at(monkeypatch, "换文件时")
    with pytest.raises(OSError):
        memo.sync()
    mend()
    assert memo.lines() == {"f1": "妈妈叫王芳", "f2": "住在曼城"} and "^f2" not in memo.about.read_text()
    erase.execute(memo.env.pool, memo.env.ctx.blobs, erase.Scope(memory="f2"), by="测试", screenpipe=None, memory_files=memo.files)
    memo.settled({"f1": "妈妈叫王芳"}, 1)
    assert "曼城" not in memo.about.read_text()


def test_the_change_is_kept_when_only_the_file_fails(memo, monkeypatch):
    """App 里改了一条、说的话记下了一条：总账提交了，文件没写成。改了就是改了（照样回那一条），文件的事另说；下次同步补上。"""
    memo.say("妈妈叫王芳")
    told = []
    memo.files.failed = told.append
    mend = breaks_at(monkeypatch, "换文件时")
    assert memo.edit("f1", "妈妈叫王芬")["line"] == "妈妈叫王芬"
    assert memory.add(memo.files, FACT, "住在曼城", APP)["id"] == "f2"
    mend()
    assert [type(e) for e in told] == [OSError, OSError] and "王芬" not in memo.about.read_text()
    memo.settled({"f1": "妈妈叫王芬", "f2": "住在曼城"}, 3, [("f1", "edit", "done")])


def test_old_versions_are_cleared_a_month_after_they_were_replaced(memo):
    """一版被后面的一版换下来满 30 天就清掉；正用着的那一版放多久都留着。"""
    memo.say("妈妈叫王芳")
    with memo.env.pool.connection() as conn:
        conn.execute("UPDATE memory_exports SET made_at = now() - interval '60 days'")
    memo.say("住在曼城")                                               # 第 1 版刚换下来：留着
    assert memo.env.scalar("SELECT count(*) FROM memory_exports WHERE kind = %s", FACT) == 2
    with memo.env.pool.connection() as conn:
        conn.execute("UPDATE memory_exports SET made_at = now() - interval '31 days'")
    memo.say("对花生过敏")
    assert memo.env.scalar("SELECT count(*) FROM memory_exports WHERE kind = %s", FACT) == 2
    assert memo.env.scalar("SELECT count(*) FROM memory_exports WHERE kind = %s", HABIT) == 1
