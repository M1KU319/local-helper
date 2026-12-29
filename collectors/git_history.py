"""本地 Git 历史采集器：把写明的那一个仓库里的提交，和每次看到的分支、标签，送进 local-helper。只读，不联网。

  python -m collectors.git_history 来源编号 仓库       读一遍就结束。来源编号例如 mac:git:example，一个仓库一个，定下来就不改

环境变量 LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN：服务器地址和一个有 write 权限的令牌。这个来源要先准了 collect 和 retain（docs/authorization.md）。

声明（docs/collector-contract.md 第 2 节）
  读什么    写明的那个仓库的 HEAD、refs、reftable、packed-refs、shallow、对象库，和 config 里的 extensions（对象、引用是哪种格式；
            由 git 挑出这一节，别的项不交给采集器）。
            不读 reflog、暂存区、工作区、远端地址、别的工作区的 HEAD。不往上找仓库，也不跟到别处：.git 不是文件夹的（另开的工作区、子模块）、
            借用别的仓库的对象的（alternates）、里面有符号链接的、缺着对象等着去远端取的（partial clone），都不读，停在 down
  权限      仓库文件夹的读权限。先问服务器再碰仓库：collect、retain 没准，或者还等本人确认的，不看仓库里有什么，不抄引用，也不跑 git
  回填      现在从引用够得着的全部提交。第一次以前就改写掉、删掉的分支不在内；两次之间改了几回，只看得见最后的样子
  编号      提交的完整编号（SHA-1 或 SHA-256）。它是内容的指纹，在哪个仓库都指同一个提交，不会重新用：重新克隆以后还是原来那几条，
            所以 streams.py 要的“哪一个库”写固定的词，不写文件夹是哪天建的
  哪个仓库  只由运行的人在命令里写明：这个来源编号就是这个仓库。换了路径、重新克隆，还是不是同一个来源，也由人定，再写进命令。
            采集器不找仓库，也不拿提交重不重合来认：复刻的、同一个模板来的，都有一样的提交，却是另一个来源，用它自己的编号。
            只挡一种：以前收过的一个都不在，停在 down。没挡住不等于是同一个。没有做的：路径不记下来，换了不会问；
            把复刻的写在原来的编号下，会接着收。换了令牌，streams.py 要本人确认（device），那只说由哪台设备来写，不说是哪个仓库
  修改      提交不会变。浅克隆的边界补上历史以后，那个提交才多一版，带上它改了哪些文件
  删除      提交不送 gone。没有引用够得着了、对象没了，写在 git.refs 里，收过的提交照样留着
  时间      提交的时间是 committer 的时间和时区，author 的在 payload 里；t_captured_ms 是看到它的时间
  成本      每次列一遍引用和对象库里的文件名，只读新的提交。浅克隆补了历史，从头读一遍
  上游      git 命令，只在 2.54 上测过。reftable 的仓库要 2.45 以上

记录
  git.commit  一个提交一条，和几个引用指着它没关系。原样的提交对象（签名、别的头也在）是它的文件，照它算得出编号。payload：
                oid、tree、parents（全部，按原来的次序）、author 和 committer（name、email、time_ms、zone 照原样）、text（提交说明）
                files            和第一个上一级（files_against，头一个提交是 null）比，改了哪些：status（A、D、M、T、R）、path、mode、blob，old_ 开头的是原来的
                                 R 是改名：Git 不记改名，这是照内容像不像认的，similarity 是像几成（100 是一个字没变）。
                                 一个提交里新旧路径各有一千多个对不上，git 不比了，只提醒一声：这个提交不收，记进 stuck
                shallow: true    浅克隆的边界：上一级不在这个仓库里，说不出改了什么，没有 files
  git.refs    每个仓库一条，引用变了才多一版，t_event_ms 是看到的时间。payload：
                refs             每个引用（HEAD 也在）的 name、oid（指着的对象，带说明的标签是标签自己）、type 和 commit（剥开标签以后）、symref
                    change       和上次看到的比：new；forward 往前走；back 退回到以前的；rewritten 旧的（from）不在新的后面，历史改写过；
                                 unknown 比不出来（旧的没了，或者浅克隆断在中间）。HEAD 和 symref 换的是指着谁，不比
                removed          不见了的引用原来指着哪个提交。名字在上一版里
                compared: false  没有上次可比：第一次，或者换了令牌
                shallow          现在的边界
                unreachable      从书签里的提交（上次的引用、上次的 unreachable、断在半路时走到的）往回走得到、对象还在、现在没有引用够得着的。
                                 按编号排，不是先后。说的是仓库里的提交图，不是收过哪些：浅克隆补了历史又马上改写的，里面有从没收过的，
                                 收没收过看 git.commit。
                                 有边界的时候说不准够不够得着，写在 undetermined
                disappeared      上次还在、现在对象没了的。只查得了上次的引用和 unreachable 里的，它们后面还没了哪些说不出
只写 Git 里有的，不猜发布、测试和用意。字不是 UTF-8 的换成 �，路径、引用名另有 _hex。
一条放不下（512 KiB）：files、text、removed、unreachable、undetermined、disappeared 只留前面一截，cut 写原来有多长，没留下的是哪些，这一条里没有。
别的一个不少，parents、refs、shallow 都在内。这样还放不下就不送：提交记进 stuck（上一级上万个），原样的对象也没送，只在仓库里；
引用停在 down（引用两三千个），提交照收，引用的变化要等放得下了才和最后送成的那次比。

书签  {"history": {"scan_ms", "first", "done", "shallow", "refs", "unreachable", "seen", "key", "stuck", "lost", "down"}}
  done 是走到哪儿了：它们和它们后面的提交都有着落。先送上一级再送下一级，每一页走一步，断在哪儿都从那儿接着来。
  引用的名字删掉以后不能还留在书签里，所以 refs、seen 是拿令牌算的指纹（服务器只有令牌的哈希，猜不了），换了令牌就从头比。

怎么读    git 在一个临时的空文件夹里跑，那里只有抄来的引用和我们自己写的 config，对象库用环境变量指过去。仓库自己的 config、hooks、attributes、
          replace、grafts、commit-graph 都不起作用：没有一处能让它跑程序、联网、换掉一个提交的样子。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator

from collectors.drain import NotNow, each, said
from collectors.streams import Found, Stream, open_stream
from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, storable

log = logging.getLogger("collectors.git_history")
STREAM = "history"
PAGE = 100          # 一批最多几个提交：每条 payload 最多 512 KiB，64 MiB 放得下
KEEP = 1000         # payload 放不下时，DETAILS 每个列表先留几项、每段字留几个字
DETAILS = ("files", "text", "removed", "unreachable", "undetermined", "disappeared")        # 截短了，提交之间的关系和引用还是全的
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
WHEN = re.compile(r"(-?\d{1,14}) ([+-]\d{1,8})", re.ASCII)
# 不影响怎么读的扩展。别的不认得：可能换了存法，照旧的读会当成引用都没了
HARMLESS = {"noop", "noop-v1", "preciousobjects", "partialclone", "worktreeconfig", "relativeworktrees"}


class Unreadable(NotNow):
    """仓库这一次读不了，或者不该读。位置不动，原因写进 down。"""


class Missing(Unreadable):
    """对象库里没有这个提交。"""


class Corrupt(Unreadable):
    """提交的内容和编号对不上。git 不一定说：它照着错的上一级往回走，真正的上一级就漏了。所以整个停下，不只放开这一个。"""


def _files(path: Path) -> Iterator[Path]:
    """path 底下的文件，path 自己是文件就是它，没有就是空的。符号链接通到没有声明的地方，管道读不到头：有一个就不读这个仓库。"""
    try:
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            for name in sorted(os.listdir(path)):
                yield from _files(path / name)
        elif stat.S_ISREG(mode):
            yield path
        else:
            raise Unreadable("仓库里有符号链接或者特殊文件，不跟过去")
    except FileNotFoundError:           # 看的时候 git 正好收拾掉了
        return


class Repository:
    """写明的那个仓库。own：我们自己的临时文件夹，git 只认得它。引用是打开那一刻抄下来的，后面不会变。"""

    def __init__(self, path: str, own: str):
        at = Path(path).absolute()
        if os.path.lexists(at / ".git"):
            at /= ".git"
            if not stat.S_ISDIR(at.lstat().st_mode):
                raise Unreadable(".git 不是文件夹：另开的工作区、子模块，或者链接，历史在别处。写明历史真正在的那个仓库")
        self.objects, self.own = at / "objects", Path(own)
        if not ((at / "HEAD").is_file() and (at / "refs").is_dir() and self.objects.is_dir()):
            raise Unreadable("这里不是 Git 仓库")
        for f in _files(self.objects):
            if f == self.objects / "info" / "alternates":
                raise Unreadable("它借用别的仓库的对象（objects/info/alternates），那个仓库没有声明")
            if f.suffix == ".promisor":
                raise Unreadable("它缺着对象，要用时去远端取（partial clone）。这里不联网，要先补全")
        (self.own / "refs").mkdir()
        for name in ("HEAD", "refs", "reftable", "packed-refs", "shallow"):         # packed-refs 在 refs 后面：git 先写进它，再删散的
            for f in _files(at / name):
                copy = self.own / f.relative_to(at)
                copy.parent.mkdir(parents=True, exist_ok=True)
                try:
                    copy.write_bytes(f.read_bytes())
                except FileNotFoundError:
                    continue
        self.env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": own, "LC_ALL": "C", "GIT_DIR": own, "GIT_OBJECT_DIRECTORY": str(self.objects),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"}
        config = "[core]\n\trepositoryformatversion = 1\n\tbare = true\n\tcommitGraph = false\n\twarnAmbiguousRefs = false\n[extensions]\n"
        for f in _files(at / "config"):
            # 一项没有，退出码是 1。文件打不开也是 1，但 git 会说一句，照样停
            found = self.git("config", "--file", str(f), "--no-includes", "-z", "--get-regexp", r"^extensions\.", ok=(0, 1))
            for item in found.decode("utf-8", "replace").split("\0")[:-1]:
                name, _, value = item.removeprefix("extensions.").partition("\n")
                if (name, value) in (("objectformat", "sha1"), ("objectformat", "sha256"), ("refstorage", "files"), ("refstorage", "reftable")):
                    config += f"\t{name} = {value}\n"
                elif name not in HARMLESS:
                    raise Unreadable("它用了这里不认得的仓库格式（config 的 extensions）")
        (self.own / "config").write_text(config)
        self.shallow = sorted((self.own / "shallow").read_text().split()) if (self.own / "shallow").exists() else []

    def git(self, *args: str, given: Iterable[str] = (), ok: tuple = (0,)) -> bytes:
        """跑一个只读的 git 命令。它说了一句什么也算没读成：跳过一个读不懂的引用，git 只提醒一声，照着算就成了引用没了。
        它说的话里有路径、引用名，不写进原因。"""
        program = shutil.which("git")
        if not program:
            raise Unreadable("找不到 git 命令")
        done = subprocess.run([program, *args], cwd=self.own, env=self.env, input="".join(f"{x}\n" for x in given).encode(), capture_output=True)
        if done.returncode not in ok or done.stderr:
            raise Unreadable(f"git {args[0]} 没读成（退出码 {done.returncode}）：仓库不完整，正在改，或者超过了 git 自己的上限")
        return done.stdout

    def kinds(self, names: list[str]) -> list[tuple[str, str]]:
        """每个名字是哪个对象、什么类型。没有的类型是 missing。"""
        out = self.git("cat-file", "--batch-check=%(objectname) %(objecttype)", given=names)
        return [tuple(line.rsplit(" ", 1)) for line in out.decode().splitlines()]

    def present(self, oids: Iterable[str]) -> set[str]:
        return {oid for oid, kind in self.kinds(sorted(oids)) if kind != "missing"}

    def commits(self, tips: Iterable[str], but: Iterable[str]) -> list[str]:
        """tips 和它们后面的提交，去掉 but 和它们后面的。上一级在前。"""
        return self.git("rev-list", "--topo-order", "--reverse", "--stdin", given=[*tips, *(f"^{x}" for x in but)]).decode().split()

    def refs(self) -> list[dict]:
        head = {"name": "HEAD", "oid": self.kinds(["HEAD"])[0][0], "symref": self.git("symbolic-ref", "-q", "HEAD", ok=(0, 1)).strip()}
        rows = [line.split(b"\0") for line in self.git("for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)").splitlines()]
        found = [head, *({"name": name, "oid": oid.decode(), "symref": to} for name, oid, to in rows)]
        out = []
        for ref, (oid, kind) in zip(found, self.kinds([f"{r['oid']}^{{}}" for r in found])):
            name, to = (_name("name", ref["name"]) if ref is not head else {"name": "HEAD"}), _name("symref", ref["symref"]) if ref["symref"] else {}
            if kind != "missing":
                out.append({**name, "oid": ref["oid"], "type": kind, **({"commit": oid} if kind == "commit" else {}), **to})
            elif ref is head and to:                                    # 还没有提交的分支
                out.append({**name, **to})
            else:
                raise Unreadable("有一个引用指着的对象不在：仓库不完整")
        return out

    def read(self, oids: Iterable[str]) -> dict[str, tuple[bytes, dict]]:
        """每个提交的原样，和 _commit 解析出来的。有一个读不了就整个抛错，由 each 一个一个来。"""
        out, at, found, compare = self.git("cat-file", "--batch", given=oids), 0, {}, []
        for oid in oids:
            end = out.index(b"\n", at)
            head = out[at:end].decode().split()
            if head[1] == "missing":
                raise Missing("对象库里没有它")
            raw, at = out[end + 1:end + 1 + int(head[2])], end + int(head[2]) + 2
            if head[1] != "commit" or hashlib.new("sha1" if len(oid) == 40 else "sha256", b"commit %d\0" % len(raw) + raw).hexdigest() != oid:
                raise Corrupt("有一个提交的内容和编号对不上：仓库坏了")
            payload = {"oid": oid, **_commit(raw)}
            found[oid] = raw, payload
            if payload["parents"] and oid in self.shallow:
                payload["shallow"] = True
            else:
                payload["files_against"] = next(iter(payload["parents"]), None)
                compare.append(" ".join([oid, *payload["parents"][:1]]))
        changed = _changes(self.git("diff-tree", "--stdin", "--root", "--always", "-r", "-z", "--raw", "--no-abbrev", "-M", "-l1000",
                                    "--no-ext-diff", "--no-textconv", given=compare))
        for oid, files in changed.items():
            found[oid][1]["files"] = files
        return {oid: (raw, _fit(payload)) for oid, (raw, payload) in found.items()}


def _name(key: str, raw: bytes) -> dict:
    """路径、引用名。不是 UTF-8 的换掉了几个字，原来的字节写成十六进制：换完一样的两个还分得开。"""
    text = storable(raw.decode("utf-8", "replace"))
    return {key: text} | ({} if text.encode() == raw else {f"{key}_hex": raw.hex()})


def _changes(out: bytes) -> dict[str, list[dict]]:
    """git diff-tree --stdin -z --raw 的输出：提交的编号，后面跟着它的每一项。"""
    found, parts = {}, iter(out.split(b"\0")[:-1])
    for part in parts:
        if not part.startswith(b":"):
            found[part.decode()] = files = []
            continue
        old_mode, mode, old, new, status = part[1:].decode().split(" ")
        item = {"status": status[0]}
        if status[0] == "R":
            item |= {"similarity": int(status[1:]), **_name("old_path", next(parts))}
        item |= _name("path", next(parts))
        item |= {"old_mode": old_mode, "old_blob": old} if old.strip("0") else {}
        files.append(item | ({"mode": mode, "blob": new} if new.strip("0") else {}))
    return found


def _commit(raw: bytes) -> dict:
    """一个提交对象里写着的。续行（签名、合并进来的标签）的键是空的，不会当成别的头。"""
    head, _, message = raw.partition(b"\n\n")
    fields = [line.partition(b" ")[::2] for line in head.split(b"\n")]
    one = {k: v for k, v in reversed(fields)}
    encoding = one.get(b"encoding", b"utf-8").decode("ascii", "replace")

    def text(of: bytes) -> str:
        try:
            return of.decode(encoding)
        except (LookupError, ValueError):           # 不认得的编码，或者写的和用的不一样
            return of.decode("utf-8", "replace")

    def person(line: bytes) -> dict:
        who, _, when = line.rpartition(b"> ")
        name, _, email = who.partition(b"<")
        time_ = WHEN.fullmatch(when.decode("ascii", "replace"))
        return {"name": text(name.strip()), "email": text(email), **({"time_ms": int(time_[1]) * 1000, "zone": time_[2]} if time_ else {})}

    return {"tree": one[b"tree"].decode(), "parents": [v.decode() for k, v in fields if k == b"parent"],
            "author": person(one.get(b"author", b"")), "committer": person(one.get(b"committer", b"")), "text": text(message)}


def _event(committer: dict) -> dict:
    """提交的时间和那时的时区。没有、写坏了、总账放不下的：时间是 0，时区不写。"""
    try:
        ms, zone = committer["time_ms"], committer["zone"]
        if not 1 < (EPOCH + timedelta(milliseconds=ms)).year < 9999:
            raise OverflowError
    except (KeyError, OverflowError):
        return {"t_event_ms": 0}
    hours, minutes = int(zone[1:3]), int(zone[3:] or 0)
    known = len(zone) == 5 and hours < 24 and minutes < 60
    return {"t_event_ms": ms, **({"tz_offset_min": (hours * 60 + minutes) * (-1 if zone[0] == "-" else 1)} if known else {})}


def _fit(payload: dict) -> dict:
    """总账存得下的样子。太大的只截短 DETAILS，cut 写原来有多长。还放不下就抛错，不送一条缺了上一级、缺了引用的。"""
    payload = storable(payload)
    if payload_bytes(payload) <= MAX_PAYLOAD_BYTES:
        return payload
    for keep in (KEEP, KEEP // 10, 0):
        cut = {k: len(payload[k]) for k in DETAILS if len(payload.get(k, ())) > keep}
        short = payload | {k: payload[k][:keep] for k in cut} | {"cut": cut}
        if payload_bytes(short) <= MAX_PAYLOAD_BYTES:
            return short
    raise Unreadable("不能截短的（上一级、引用、浅克隆的边界）一条记录放不下")


def _record(stream: Stream, raw: bytes, payload: dict, scan_ms: int) -> tuple[dict, dict]:
    """一个提交 →（一条记录，它的文件）。"""
    when, sha = _event(payload["committer"]), hashlib.sha256(raw).hexdigest()
    if not when["t_event_ms"] and payload["committer"].get("time_ms") != 0:
        payload = {**payload, "time_from": "unknown"}
    return ({"source": stream.source, "kind": "git.commit", "ext_id": stream.ext_id(payload["oid"]), **when, "t_captured_ms": scan_ms,
             "payload": payload, "blobs": [{"sha256": sha, "role": "original", "mime": "application/octet-stream"}]},
            {sha: (raw, "application/octet-stream")})


def _moved(repo: Repository, old: str, new: str, here: set[str]) -> str:
    """一个引用从 old 到了 new，是哪一种。"""
    if not (old in here and new):
        return "unknown"
    if not repo.commits([old], [new]):
        return "forward"
    if not repo.commits([new], [old]):
        return "back"
    return "unknown" if repo.shallow else "rewritten"


def _collect(repo: Repository, stream: Stream, now_ms: int, today: str) -> dict:
    before = stream.state
    state = {"done": [], "shallow": [], "refs": {}, "unreachable": [], "stuck": {}, **{k: v for k, v in before.items() if k != "down"}}
    scan_ms = max(now_ms, state.get("scan_ms", 0) + 1)                  # 钟往回拨过，也排在上一次后面
    total = {"new": 0, "same": 0, "refused": 0}

    def mark(*what: object) -> str:
        return hmac.new(stream.client.headers["Authorization"].encode(), json.dumps([stream.source, *what]).encode(), "sha256").hexdigest()[:32]

    def save(records: list[dict], to: dict, blobs: dict | None = None) -> None:
        nonlocal state
        to = {k: v for k, v in to.items() if v or k != "stuck"} | {"scan_ms": scan_ms, "shallow": repo.shallow}
        receipt = stream.save(records, to, blobs)
        state = {"stuck": {}, **to}
        for k in total:
            total[k] += receipt[k]

    held = {*state["done"], *state["refs"].values(), *state["unreachable"]} - {""}
    here = repo.present(held | {state["first"]} if "first" in state else held)
    if held and not here:
        raise Unreadable("以前收过的提交一个都不在：换了一个仓库，或者历史整个重写过、旧的也清掉了。另一个仓库用它自己的来源编号")
    refs = repo.refs()
    tips = sorted({r["commit"] for r in refs if "commit" in r})
    if set(state["shallow"]) - set(repo.shallow):                       # 以前的边界后面有了历史，挡在 done 后面，从头读
        state["done"] = []
    todo = repo.commits(tips, here.intersection(state["done"]))
    if todo:
        state.setdefault("first", todo[0])

    def deliver(page: list[str], got: dict) -> None:
        """这一页和走过它以后的位置一起送。没成的记进 stuck，别的照送。"""
        done, stuck = set(state["done"]), dict(state["stuck"])
        lost = state.get("lost")
        for oid in page:
            if isinstance(got[oid], Missing) and oid in stuck:          # 一直没收成，现在那头也没有了
                lost = {"n": (lost or {}).get("n", 0) + 1, "last": oid, "why": stuck.pop(oid), "day": today}
            elif isinstance(got[oid], Exception):
                stuck.setdefault(oid, f"{said(got[oid])}（{today} 起）")
                log.warning("提交 %s 没收成，别的照收，每一轮再试它：%s", oid, stuck[oid])
            else:
                stuck.pop(oid, None)
                done -= set(got[oid][1]["parents"])
            done |= {oid} & new
        good = [oid for oid in page if not isinstance(got[oid], Exception)]
        made = [_record(stream, *got[oid], scan_ms) for oid in good]
        try:
            save([r for r, _ in made], {**state, "done": sorted(done), "stuck": stuck, **({"lost": lost} if lost else {})},
                 {sha: b for _, blobs in made for sha, b in blobs.items()})
        except UploadError as e:                                        # 什么都没存，位置没动
            bad = e.body.get("bad") if e.status == 422 and isinstance(e.body, dict) else None
            if bad and bad[0]["line"] > 1:                              # 第 1 行是批次头
                deliver(page, got | {good[b["line"] - 2]: NotNow(f"总账不收：{b['error']}") for b in bad})
            elif e.status == 413 and len(page) > 1:
                for oid in page:
                    deliver([oid], got)
            elif e.status == 413 and good:
                deliver(page, {page[0]: NotNow("提交对象太大，总账不收")})
            else:
                raise

    new = set(todo)
    order = [oid for oid in state["stuck"] if oid not in new] + todo
    for n in range(0, len(order), PAGE):
        page = order[n:n + PAGE]
        got = each({oid: oid for oid in page}, repo.read, lambda: os.stat(repo.objects))
        for corrupt in (x for x in got.values() if isinstance(x, Corrupt)):
            raise corrupt
        deliver(page, got)

    # 走完了：这一刻的引用，和上一次比
    loose = sorted(repo.commits(here & held, tips))                     # 是一个集合：git 给的次序每次可能不同，不排就成了新的一版
    seen = {"refs": refs, "shallow": repo.shallow, "undetermined" if repo.shallow else "unreachable": loose}
    gone, was, now = sorted(held - here), state["refs"], {}
    comparable = state.get("key") == mark("key")
    shown = []
    for ref in refs:
        name, commit = mark("ref", ref.get("name_hex", ref["name"])), ref.get("commit", "")
        now[name] = commit
        if comparable and "symref" not in ref and ref["name"] != "HEAD" and was.get(name) != commit:
            ref = {**ref, **({"change": _moved(repo, was[name], commit, here), "from": was[name] or None} if name in was else {"change": "new"})}
        shown.append(ref)
    records = []
    if gone or state.get("seen") != mark("seen", seen):
        removed = [{"commit": was[name] or None} for name in was if name not in now] if comparable else []
        records = [{"source": stream.source, "kind": "git.refs", "ext_id": stream.ext_id("refs"), "t_event_ms": scan_ms, "t_captured_ms": scan_ms,
                    "payload": _fit({**seen, "refs": shown, "removed": removed, "disappeared": gone, "compared": comparable})}]
    save(records, {**state, "done": tips, "refs": now, "unreachable": loose, "key": mark("key"), "seen": mark("seen", seen)})
    return {**total, "stuck": len(state["stuck"]), "lost": state.get("lost", {}).get("n", 0)}


def sync(client: Client, source: str, path: str, now_ms: int, today: str) -> dict:
    """读一遍 path 这个仓库。返回新的、一样的、拒收的、没收成的、丢了的各几条。读不了：位置不动，原因写进 down，抛 NotNow。
    没准的（UploadError 403）、待定的（Pending）在碰仓库以前就停。path 是空的，连服务器也不问，书签不动。"""
    if not path:                                                        # Path("") 是当前文件夹：没写明的仓库。要读当前文件夹，写明 .
        raise NotNow(f"{source}：仓库的路径是空的。要读当前文件夹，写 .")
    # 编号是内容的指纹，在哪个仓库都指同一个提交：哪一个库是固定的词，以前的编号永远算数，认这条流用不着看仓库。
    # 这不说明 path 还是那个仓库：那由写命令的人定，_collect 只挡以前的提交一个都不在的
    stream = open_stream(client, source, STREAM, Found("git", "git", lambda position: True), today)
    since = stream.state.get("down", {})                                # 提交照收会去掉 down；引用还停着，日子还是开始的那天
    with tempfile.TemporaryDirectory(prefix="git-history-") as own:
        try:
            return _collect(Repository(path, own), stream, now_ms, today)
        except (Unreadable, OSError) as e:
            why = str(e) if isinstance(e, Unreadable) else f"读不了仓库：{type(e).__name__}"          # OSError 里有路径
            if stream.state:                                            # 还没有位置的不写：什么都没收过
                stream.save([], {**stream.state, "down": {"day": today, **since, "why": why}})
            raise NotNow(f"{source}：{why}") from None


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if len(argv) != 2:
        print(__doc__)
        return 2
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    try:
        print(json.dumps(sync(client, *argv, int(time.time() * 1000), str(date.today()))))
    except NotNow as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
