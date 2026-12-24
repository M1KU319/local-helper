"""总账和用户手改的文件两头同步（secretary/memory.py、handfile.py，docs/秘书后台.md「它记住什么」）：断在每一步、编辑器里开着旧的一份、
两边都改、抄成两行、挪节、改编号、删版次行。真的数据库、真的文件；话、名字全是编的。"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

import pytest

from local_helper import erase
from local_helper.secretary import CORRECTION, FACT, HABIT, corrections, ledger, memory

APP = {"by": "app", "device_id": "dev_test"}


class Crash(Exception):
    """断电。"""


class Memo:
    """记忆的两个文件和总账。say：程序从他的话里记下一条（remember.py 的走法：读回、写总账、写文件）。"""

    def __init__(self, env, tmp_path: Path):
        self.env, self.about, self.habits = env, tmp_path / "关于我.md", tmp_path / "我的习惯.md"
        self.files = memory.Files(env.pool, env.ctx.blobs, 1 << 22, self.about, self.habits)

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
    memory.edit(memo.files, "f3", None, APP)                         # f3 先去掉
    n, had = memo.versions(), memo.corrections()
    for mid, line in (("f1", "妈妈叫王芳，住在伦敦"), ("f2", None), ("f3", "对花生过敏")):
        mend = breaks_at(monkeypatch, step)
        with pytest.raises((Crash, OSError)):
            memory.edit(memo.files, mid, line, APP)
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
                memory.edit(memo.files, mid, line, APP)
            mend()
        memo.settled({"f1": "妈妈叫王芬", "f3": "左脚穿 44 码"}, 7, done)
    else:
        memo.settled({"f1": "妈妈叫王方", "f3": "左脚穿 43 码"}, 5, done)


def test_he_changes_it_back_after_a_failed_write(memo, monkeypatch):
    """他改了一行、删了一行，读回了、文件没重写成；他又改回去、写回来：照他最后写的。"""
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
    assert memo.lines() == {"f1": "妈妈叫王芳", "f2": "住在曼城"}


# ───────────── 编辑器里开着旧的一份 ─────────────

def test_an_old_buffer_does_not_delete_what_came_later(memo):
    """他开着旧的一份：程序加了一条、App 里改了一条、去掉了一条；他改了一处存盘。他改的在，程序加的在，没碰的照总账。"""
    for x in ("妈妈叫王芳", "住在曼城", "对花生过敏", "左脚穿 43 码"):
        memo.say(x)
    old = memo.about.read_text()
    memo.say("猫叫咪咪", "其他")
    memory.edit(memo.files, "f2", "住在伦敦", APP)
    memory.edit(memo.files, "f3", None, APP)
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
    memory.edit(memo.files, "f2", "猫叫咪咪，三岁", APP)
    memory.edit(memo.files, "f1", "妈妈叫王芬", APP)
    n = memo.versions()
    memo.save(buf.replace("妈妈叫王芳", "妈妈叫王方") + "\n- 狗叫旺财\n")
    memo.settled({"f1": "妈妈叫王芬", "f2": "猫叫咪咪，三岁", "f3": "对花生过敏", "f4": "狗叫旺财"}, n + 1,
                 [("f1", "edit", "done")])


def test_both_changed_the_same_line(memo):
    """两边都改了同一条：以他手改的为准，另一头的留在历史里。他删的是旧的那句，后来说了新的：新的留着。"""
    for x in ("住在曼城", "妈妈叫王芳"):
        memo.say(x)
    old = memo.about.read_text()
    memory.edit(memo.files, "f1", "住在伦敦", APP)
    memory.edit(memo.files, "f2", "妈妈叫王芬", APP)
    memo.save(old.replace("住在曼城", "住在利兹").replace("- 妈妈叫王芳 ^f2\n", ""))
    memo.sync()
    assert memo.lines() == {"f1": "住在利兹", "f2": "妈妈叫王芬"}
    assert memo.env.scalar("SELECT json_agg(payload->>'line' ORDER BY seq) FROM records WHERE ext_id = 'f1'") == ["住在曼城", "住在伦敦", "住在利兹"]


def test_an_old_buffer_edits_a_line_that_was_dropped(memo):
    """App 里去掉了一条，旧的一份里他改了那一行的字：以他手改的为准，回到在用。只是还留着那一行：照旧不在用。"""
    for x in ("住在曼城", "妈妈叫王芳"):
        memo.say(x)
    old = memo.about.read_text()
    memory.edit(memo.files, "f1", None, APP)
    memory.edit(memo.files, "f2", None, APP)
    memo.save(old.replace("住在曼城", "住在利兹"))
    memo.sync()
    assert memo.lines() == {"f1": "住在利兹"}


def test_he_saves_while_the_file_is_being_written(memo, monkeypatch):
    """程序读完、正要换文件，他存了盘：从头再来，他那一下不丢。"""
    memo.say("妈妈叫王芳")
    render, did = memory.render, []

    def saves(kind, entries):                                         # 读完了、还没换文件的时候他存盘
        out = render(kind, entries)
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
    """末尾有一行版次；只有它不一样：不重写，不涨版次。他删了这一行：照最后写出去的那一版比，删的、改的、加的都算。
    在这一行后面接着写、直接打在它后面：照收。"""
    for x in ("妈妈叫王芳", "住在曼城"):
        memo.say(x)
    text = memo.about.read_text()
    (v,) = re.findall(r"\n%% 第 ([0-9]+) 版 %%\n$", text)
    memo.sync()
    assert memo.about.read_text() == text
    memo.save(text.replace(f"%% 第 {v} 版 %%\n", ""))
    was = memo.about.read_text()
    memo.sync()
    assert memo.about.read_text() == was and memo.versions() == 2
    memo.save(was.replace("- 住在曼城 ^f2\n", "- 猫叫咪咪\n").replace("王芳", "王方"))
    memo.settled({"f1": "妈妈叫王方", "f3": "猫叫咪咪"}, 5, [("f1", "edit", "done"), ("f2", "remove", "done")])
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


def test_an_unknown_version_deletes_nothing(memo):
    """带的版次表里没有（表清空了、他改了那个数、两份拼在一起）：不推断删除，不拿旧的字盖新的；没编号的新行、总账里从没有过的字照收。"""
    for x in ("妈妈叫王芳", "住在曼城", "对花生过敏"):
        memo.say(x)
    old = memo.about.read_text()
    memory.edit(memo.files, "f2", "住在伦敦", APP)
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
    memory.edit(memo.files, "f3", "对花生和虾过敏", APP)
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


# ───────────── 删除 ─────────────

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
    assert memory.edit(memo.files, "f1", "妈妈叫王芬", APP)["line"] == "妈妈叫王芬"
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
