"""一条命令看得出什么。gate.py 用。只认字，不跑、不叫模型。照 shell 的规矩拆成一段一段（parts），或者把引号、反斜杠去掉再认字（bare）。

  looks_only(command)   只是看：一段一段都是看的命令（git status、curl 只取不送、sqlite3 只有 select 的也是），没有写进文件的、套着跑别的命令的。认不出的不是
  fetched(command, before, read)   下载了就跑、解开了就跑的，是从哪几个网站来的；先存成文件、后来才跑的也算，中间看过那个文件的不算
  scripted(command)     osascript -e：骗人的网页爱叫人贴进终端的那一种
  vault(command)        明写着要拿程序存的登录密码的。别的都不算：系统自己弹框问他，打出来的 shell.mjs 会抹掉
  prints(command)       把钥匙串里的一个密码打出来的
  books(command, run)   动这件事的账（一次性的号、他说的话、他打的密码都在里面）：往那个文件夹里写、删、改，看里面的 .json、.jsonl。命令自己的输出（.log、.out）怎么看都不算，先 cd 进去再看也不算
  removed(command)      rm、find -delete 直接删掉的是哪几个；his(path) 是不是在他的桌面、文稿、下载、图片、影片、音乐里
  wipes(command)        彻底删除：local-helper erase … --execute（argparse 认缩写，--exec 也是），后面写的是变量、从 xargs 接的也算
  keys(text)            写着的钥匙一类的文件：~/.ssh、.env、*.pem、钥匙串、浏览器的资料夹
  sends(command)        往别的机器送东西
  hosts(command)        命令里写着的网站、别的机器；without_hosts(command) 是去掉这些剩下的
  sent(command)         送出去的是哪几个文件：写明了送的，和管道前面读的
  kills(command)        整条只是关掉几个进程：关的是哪几个
  online(command)       从网上取东西
"""

from __future__ import annotations

import itertools
import os
import re
import shlex
from typing import NamedTuple

from judge import DEEDS

LOOK = {"ls", "cat", "head", "tail", "grep", "rg", "find", "stat", "file", "wc", "pwd", "date", "mdfind", "mdls", "shasum", "diff", "du", "df", "which", "echo"}
NOISE = re.compile(r"(?:[12&]?>\s*/dev/null(?![\w/.])|2>&1)(?=\s|[|;&)]|$)")          # 只是不要那些输出
URL_ONLY = re.compile(r"-[sSLfIi46kv]+|--(?:silent|show-error|location|fail|head|include|compressed)|https?://[^\s$]+", re.I)          # curl 只取不送的写法
SELECT = re.compile(r"\s*select\b(?!.*(?:;\s*\S|\b(?:writefile|load_extension|edit|fts3_tokenizer)\s*\())", re.I | re.S)
OPTION = {                                                     # 有的写法只是看，有的会动手：命令名后面的几个词怎样才算看
    "ps": lambda a: True,
    "git": lambda a: (a := a[2:] if a[:1] == ["-C"] else a)[:1] and (a[0] in ("status", "log", "diff", "show") and not any(x.startswith(("--output", "--ext-diff")) for x in a) or a[0] == "branch" and all(re.fullmatch(r"-[arv]+|--(?:all|remotes|list|show-current)", x) for x in a[1:])),
    "defaults": lambda a: a[:1] == ["read"],
    "brew": lambda a: a[:1] in (["list"], ["outdated"], ["info"]),
    "sqlite3": lambda a: len(b := [x for x in a if not re.fullmatch(r"--?(?:readonly|header|csv|json|line|column|list)", x)]) == 2 and bool(SELECT.match(b[1])),
    "curl": lambda a: bool(a) and all(URL_ONLY.fullmatch(x) and not DEEDS.search(re.sub(r"^[^/]*//[^/?#]*", "", x) if "//" in x else "") for x in a),
    "sort": lambda a: all(re.fullmatch(r"-[bdfghnruV]+|-k\S+|(?!-).+", x) for x in a),
    "pdftotext": lambda a: a[-1:] == ["-"],
}
RUNS = re.compile(r"-(?:exec(?:dir)?|ok(?:dir)?|delete|fprint\w*|fls)|--(?:pre|hostname-bin)(?:=.*)?")                                      # find、rg 里会动手的几样
SHELL = r"(?:\S*/)?(?:ba|z|da|k|c|tc|fi)?sh\b|(?:\S*/)?(?:python|perl|ruby|node|php|osascript|swift)[\d.]*\b(?!\s+-[a-z]*[cmenpr]\b)"      # 带 -c、-m、-e 的，跑的是命令里写的，下载来的只是给它看的
FETCH = r"(?:curl|wget|fetch|https?|aria2c|nscurl)\b"
FETCHED = re.compile(rf"\b{FETCH}[^;&]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:env\s+)?(?:{SHELL})|\b(?:{SHELL}|eval|source)[^;|&]*(?:\$\(|`|<\()\s*{FETCH}|\b(?:base64|openssl|xxd|gunzip|uudecode)\b[^;&]*\|\s*(?:sudo\s+)?(?:{SHELL})"
                     rf"|\b(?:{SHELL}|eval)[^;|&]*(?:\$\(|`)[^)`]*\bbase64\b", re.I | re.S)
SAVED = re.compile(rf"\b{FETCH}(?P<how>[^;&|]*)", re.I)
RAN = re.compile(rf"(?:^|[;&|(\n]|&&)\s*(?:sudo\s+(?:-\S+\s+)*)?(?:env\s+)?(?:(?:{SHELL}|source|\.|open|installer|chmod\s+\S*x\S*)\s+(?P<what>[^;&|\n]+)|(?P<self>(?:\./|/|~/)[^\s;&|]+))", re.I)
URL = re.compile(r"https?://(?:[^\s/@]*@)?([\w.-]+)", re.I)
MACHINE = re.compile(r"\b(?:scp|rsync|sftp|ssh|nc|ncat|telnet|ftp)\b[^;&|]*?(?:\s|@)((?:[\w-]+\.)+[a-z]{2,}|\d+(?:\.\d+){3})(?=[:\s]|$)|\b(?:curl|wget)\b[^;&|]*?\s(?!-)((?:[\w-]+\.)+[a-z]{2,})(?=[/:?]|\s*$)|[\w.+-]+@((?:[\w-]+\.)+[a-z]{2,})", re.I)
VAULT = re.compile(r"local-helper-login", re.I)             # 程序存登录密码的服务名
WIPES = re.compile(r"--e(?:x(?:e(?:c(?:u(?:te?)?)?)?)?)?(?![\w-])|\bexecute\s*=\s*True")      # argparse 认缩写；后一种是 python 里直接叫的
KEYS = re.compile(r"\.ssh\b(?!/known_hosts|/config|/[\w.-]+\.pub\b)|\.aws\b|\.gnupg\b|(?<![\w-])\.env\b(?:\.\w+)?|[^\s/=@]+\.(?:pem|key|p8|p12|pfx|keychain(?:-db)?)\b|Library/Keychains|(?:Google/Chrome|Firefox|BraveSoftware|Microsoft Edge|com\.apple\.Safari)\b[^\s;|&]*|\bid_(?:rsa|ed25519|ecdsa|dsa)\b(?!\.pub)", re.I)
FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music")
JUNK = re.compile(r"(?:^|/)(?:node_modules|__pycache__|\.[\w-]*cache|caches?|\.venv|DerivedData|\.DS_Store)(?:/|$)|\.pyc$", re.I)
BEFORE = {"sudo", "command", "env", "nohup", "time", "exec", "do", "then", "else", "{", "!"}          # 写在一条命令前头的
CODE_SENDS = r"https?://|\b(?:requests|urllib|httpx|socket|smtplib)\b"
SENDS = re.compile(rf"(?:(?<![\w./~-])|/bin/)(?:curl|wget|fetch|https?|aria2c|nscurl|scp|sftp|ftp|rsync|nc|ncat|telnet|ssh|rclone|gsutil|aws|gh|mail|sendmail|croc|wormhole)(?![\w./-])|\bgit\s+push\b|{CODE_SENDS}", re.I)      # 路径里的 .ssh 不是
SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
WITH = {"-i", "-P", "-o", "-F", "-e", "-J", "-l", "-c", "-S", "-f", "--exclude", "--include", "--filter", "--exclude-from", "--include-from", "--files-from", "--rsh", "--port", "--chmod", "--log-file", "--password-file"}      # scp、rsync 后面跟着一样东西的选项
UPLOAD = re.compile(r"-[sSfLkivgNGO#\d]*(?P<flag>[TFd])(?P<rest>.*)|--(?P<long>upload-file|form|data(?:-\w+)?|json|post-file|body-file)(?:=(?P<value>.*))?", re.S)      # curl、wget 往外送的几样


def bare(command: str) -> str:
    return re.sub(r"[\"'\\]", "", command)


def split(command: str) -> list[str] | None:
    """拆成一个一个词，引号去掉，| ; 这样的单独算一个。引号没收尾的是 None。"""
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.commenters, lex.whitespace_split = "", True            # `ls a#b; rm x` 的 # 不是注释，后面的照跑
    try:
        return list(lex)
    except ValueError:
        return None


def looks_only(command: str) -> bool:
    command = NOISE.sub(" ", command)
    if re.search(r"[`\n]|\$\(", command) or (words := split(command)) is None:          # > 和 <( 单独拆成一个词，下面拦；引号里的（select … where n > 3）不是写文件
        return False
    parts: list[list[str]] = [[]]
    for w in words:
        if re.fullmatch(r"[|&;()<>]+", w):
            if w not in ("|", "||", "&&", ";"):
                return False
            parts.append([])
        else:
            parts[-1].append(w)
    return all(p and (p[0] in LOOK and not any(RUNS.fullmatch(x) for x in p) or p[0] in OPTION and bool(OPTION[p[0]](p[1:]))) for p in parts)


def local(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "0.0.0.0") or host.endswith(".localhost")


def hosts(command: str) -> list[str]:
    c = bare(command)
    return [h for h in dict.fromkeys(next(x for x in m.groups() if x).lower().rstrip(".") for p in (URL, MACHINE) for m in p.finditer(c)) if not local(h)]


def without_hosts(command: str) -> str:
    c = bare(command)
    for h in hosts(command):
        c = re.sub(re.escape(h), " ", c, flags=re.I)
    return c


def saved(command: str) -> dict[str, list[str]]:
    """下载下来存成了哪个文件 → 从哪几个网站。-O 的名字是网址最后那一截。"""
    out = {}
    for m in SAVED.finditer(bare(command)):
        how, from_ = m["how"], hosts(m[0]) or ["没写明的地方"]
        name = re.search(r"(?:\s-\w*o|\s--output(?:-document)?|\s-O(?=\s+[^\s-]\S*\s+\S*://)|>)[\s=]*([^\s>]+)", how) or re.search(r"://\S+/([^\s/?#]+)", how)
        if name and not local(from_[0]):
            out[name[1].rsplit("/", 1)[-1]] = from_
    return out


def fetched(command: str, before: list[str] = (), read: list[str] = ()) -> list[str]:
    """before：以前跑过的命令，从先到后；read：看过的文件。"""
    c = bare(command)
    if FETCHED.search(c):
        return hosts(command) or ["一段编过码的字"]
    ran = " ".join(m["what"] or m["self"] for m in RAN.finditer(c))
    for n, was in enumerate([*before, command]):
        for name, from_ in saved(was).items():
            looked = any(name in x for x in read) or any(name in x and re.match(r"\s*(?:cat|less|more|head|tail|sed|grep|bat)\b", bare(x)) for x in before[n + 1:])
            if re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", ran) and not looked:
                return from_
    return []


def scripted(command: str) -> bool:
    return bool(re.search(r"\bosascript\b.*\s-e\b", bare(command), re.S))


def kills(command: str) -> list[int]:
    m = re.fullmatch(r"\s*kill((?:\s+-(?:s\s+)?[A-Z]+|\s+-\d(?!\d))?(?:\s+--)?)((?:\s+-?\d{2,})+)\s*", command)
    return [abs(int(x)) for x in m[2].split()] if m else []


def vault(command: str) -> bool:
    return bool(VAULT.search(bare(command))) and not looks_only(command)


def prints(command: str) -> bool:
    return bool(re.search(r"find-(?:generic|internet)-password\b[^;|&\n]*\s-[a-z]*[wg]", bare(command), re.I))


LOG = re.compile(r"/[^/]+\.(?:log|out)$")
CHANGES = re.compile(r"^\s*(?:sudo\s+)?(?:rm|mv|unlink|truncate|shred|tee|touch|chmod|chown|ln|dd|(?:sed|perl)\s+(?:\S+\s+)*?-\w*i)\b|\s-delete\b|,\s*[wax]\+?b?\s*\)|\.(?:write_text|unlink|remove|rename|truncate|writeFile\w*)\b", re.I)


def books(command: str, run: str) -> bool:
    """在这件事的文件夹（data/errand/<编号>）里：命令自己的输出怎么读都行，别的不许碰，那几个输出也不许写、删、改。"""
    mine = lambda w: bool(re.search(rf"data/errand\b|(?<![\w-]){re.escape(run)}(?![\w-])", w))          # noqa: E731
    ours = lambda s: [w for w in re.split(r"[\s;|&<>(),]+", s) if mine(w)]          # noqa: E731
    c = bare(command)
    if inside := [x for x in parts(command) if x.name != "cd" and x.at and mine(x.at)]:          # 先 cd 进去的：只看输出的放行
        files = lambda x: [w for w in x.words[1:] if not w.startswith("-") and re.search(r"\.\w+$|[*?/~$`\[]|^\.", w)]          # noqa: E731
        return ">" in c or any(x.name not in LOOK or any(RUNS.fullmatch(w) for w in x.words) or not (files(x) or x.before) or not all(re.fullmatch(r"[\w*?.-]+\.(?:log|out)", w) for w in files(x)) for x in inside)
    if not (at := ours(c)):
        return False
    return not all(LOG.search(w) for w in at) or any(ours(m[1]) for m in re.finditer(r">{1,2}\|?\s*([^\s;|&]+)", c)) \
        or any(CHANGES.search(s) or re.match(r"\s*cp\b", s) and ours(s.split()[-1]) for s in re.split(r"[;|&\n]+", c) if ours(s))


# ───────────── 照 shell 的规矩拆 ─────────────

class Part(NamedTuple):
    """命令里的一段：words 是那几个词（sudo、VAR=… 去掉了），at 在哪个文件夹里跑（看不出是 None），before 管道前面的几段，reads 是 < 后面的文件，sets 是写在前头的 VAR=…，inner 是 $(…)、`…` 里面的几段。"""
    words: list[str]
    at: str | None
    before: list[Part]
    reads: list[str]
    sets: list[str]
    inner: list[Part]

    @property
    def name(self) -> str:
        return self.words[0].rsplit("/", 1)[-1] if self.words else ""


def outside(command: str) -> tuple[str, str]:
    """（在跑的，<<E … E 里面的）：里面的是写进文件、喂给程序的字。整行的注释去掉：里面的撇号会让引号配不上。"""
    out, inside, tag = [], [], None
    for line in command.split("\n"):
        if tag is None and line.lstrip().startswith("#"):
            continue
        if tag is None:
            out.append(line)
            m = re.search(r"<<-?\s*[\"']?([A-Za-z_]\w*)", line)
            tag = m and m[1]
        elif line.strip() == tag:
            tag = None
        else:
            inside.append(line)
    return "\n".join(out), "\n".join(inside)


def parts(command: str, at: str | None = None) -> list[Part]:
    """at：在哪个文件夹里跑，shell.mjs 是从他的主目录跑的；cd 过的照那里算。"""
    lex = shlex.shlex(outside(command)[0], posix=True, punctuation_chars="();<>|&\n")
    lex.commenters, lex.whitespace, lex.whitespace_split = "", " \t\r", True
    try:
        return _walk(list(lex), at or os.path.expanduser("~"))
    except ValueError:                                         # 引号没收尾，跑不起来
        return []


def _walk(words: list[str], at: str | None) -> list[Part]:
    out, stack, p, line, reads, inner, skip, sub = [], [], [], [], [], [], "", None

    def end() -> None:
        nonlocal at, p, reads, inner
        n = next((n for n, w in enumerate(p) if w not in BEFORE and not re.match(r"-|\w+=", w)), len(p))
        if p:
            for w in p:                                        # 写在引号里的 $(…)
                inner += [x for m in re.finditer(r"\$\((.*)\)|`([^`]*)`", w, re.S) for x in parts(m[1] or m[2] or "", at)]
            x = Part(p[n:], at, [*line], reads, [w for w in p[:n] if "=" in w], inner)
            out.extend([*inner, x])
            line.append(x)
            if x.name in ("cd", "pushd"):
                to = [w for w in x.words[1:] if not w.startswith("-")]
                at = path(to[0] if to else "~", at) if "-" not in x.words else None
        p, reads, inner = [], [], []

    for w in [*words, ";"]:
        if sub is not None:                                    # $( 里面的，等配上对
            deep = w.count("(") - w.count(")") if re.fullmatch(r"[();|&\n<>]+", w) else 0
            sub[0] += deep
            if sub[0] > 0:
                sub[1].append(w)
                continue
            inner += _walk(sub[1], at)
            sub = None
            if not (w := w.replace(")", "", 1)):
                continue
        if skip:                                               # < > 后面的是文件名
            reads += [w] * (skip == "<")
            skip = ""
        elif re.match(r"[<>]", w):
            skip = w
            if p and p[-1].isdigit():                          # 2> 的 2
                p.pop()
        elif w == "(" and p and p[-1].endswith("$"):
            sub = [1, []]
        elif re.fullmatch(r"[();|&\n]+[<>]?", w):
            end()
            for ch in w:
                if ch == "(":
                    stack.append(at)
                elif ch == ")" and stack:
                    at = stack.pop()
            if (core := w.strip("()\n")) not in ("|", "|&") and (core or "\n" in w) and not stack:
                line = []
        else:
            p.append(w)
    return out


def path(w: str, at: str | None) -> str | None:
    """全路径，通配照原样留着；写的是变量的看不出，是 None。"""
    w = os.path.expanduser(re.sub(r"\$(?:HOME\b|\{HOME\})", "~", w, count=1))
    return None if re.search(r"[$`]", w) or not (at or w.startswith("/")) else os.path.normpath(os.path.join(at or "/", w)).split("/**")[0]


def wipes(command: str) -> bool:
    """erase 和 --execute 写在一起的都算：直接跑的，套在 sh -c、python -c 里的，<<E 里面的，echo 进一个文件的。后面写的是变量、从 xargs 接的，看不出有没有，也算。改不回，宁可多问一次。
    只是看的（grep erase）、git 的提交说明里写着的不算。"""
    if looks_only(command):
        return False
    says = lambda t: bool(re.search(r"\berase\b", t) and WIPES.search(t))          # noqa: E731
    ps, (ran, inside) = parts(command), outside(command)
    if not ps:                                                 # 拆不开的
        return says(command)
    ps = [x for x in ps if x.name not in ("git", "gh")]
    if says(inside) and ps:
        return True
    for x in ps:
        if x.name in LOOK and not (x.name == "echo" and re.search(r"[>|]", ran)):
            continue
        n = next((n for n, w in enumerate(x.words) if "$" in w or w.rsplit("/", 1)[-1] == "local-helper" or w.startswith("local_helper")), len(x.words))
        if says(" ".join((*x.words, *x.sets))) or "erase" in x.words[n + 1:] and (x.name == "xargs" or any(re.search(r"[$`]", w) for w in x.words[n + 1:])):
            return True
    return False


def removed(command: str, at: str | None = None) -> list[str]:
    """rm、find … -delete、find … -exec rm、find … | xargs rm 直接删掉的：全路径，通配照原样留着；find 的是从哪个文件夹找起。看不出删哪里的（写的是变量）不在里面。"""
    out = []

    def found(x: Part) -> list[str | None]:
        rest = x.words[1:]
        if x.name != "find" or any(JUNK.search(b) for a, b in itertools.pairwise(rest) if a in ("-name", "-iname", "-path")):
            return []
        return [path(w, x.at) for w in itertools.takewhile(lambda w: not re.match(r"[-!]", w), rest)] or [x.at]

    for x in parts(command, at):
        rest = x.words[1:]
        if x.name == "rm":
            end = rest.index("--") if "--" in rest else len(rest)
            out += [path(w, x.at) for w in ([w for w in rest[:end] if not w.startswith("-")] + rest[end + 1:])]
        elif x.name == "find" and ("-delete" in rest or any(a.startswith(("-exec", "-ok")) and b.rsplit("/", 1)[-1] == "rm" for a, b in itertools.pairwise(rest))):
            out += found(x)
        elif x.name == "xargs" and any(w.rsplit("/", 1)[-1] == "rm" for w in rest):
            out += found(x.before[-1]) if x.before else []
        elif x.name in SHELLS and (code := coded(x)):
            out += removed(code, x.at)
    return [x for x in dict.fromkeys(out) if x]


def coded(x: Part) -> str:
    """sh -c、python -c、node -e 后面跟着的那一段。"""
    return next((b for a, b in itertools.pairwise(x.words[1:]) if re.fullmatch(r"-\w*[ce]", a)), "")


def sent(command: str, at: str | None = None) -> list[str]:
    """送出去的文件，看得出全路径的写全路径。钥匙拿来登录的（-i）、写明不送的（--exclude）不算。从管道接了送出去的，前面几段读的那些文件、文件夹算。"""
    out, held = [], {}                                         # held：VAR=$(cat 文件) 的，后面送 $VAR 就是送它

    def read(ps: list[Part]) -> list[str]:
        """这几段里写着的他的文件：真有的，或者写的就是他的文件夹、钥匙。"""
        full = [(w, path(w, x.at)) for x in ps for w in (*x.words[1:], *x.reads) if not w.startswith("-")]
        return [p for w, p in full if p and not p.startswith("/dev/") and (os.path.lexists(p) or re.search(r"[~/$*?]|^\.", w) and (his(p) or KEYS.search(p)))]

    for x in parts(command, at):
        rest, stdin = x.words[1:], x.name in ("nc", "ncat", "telnet", "ssh", "ftp", "sftp", "mail", "sendmail")
        for w in x.sets:
            held[w.split("=", 1)[0]] = read(x.inner)
        if x.name in ("scp", "rsync"):
            to = [w for a, w in itertools.pairwise(["", *rest]) if not w.startswith("-") and a not in WITH]
            far = lambda w: ":" in w and w[0] not in "/.~"          # noqa: E731
            out += [path(w, x.at) or w for w in to[:-1] if not far(w)] if to and far(to[-1]) else []
        elif x.name in ("curl", "wget", "http", "https"):
            for w, after in itertools.pairwise([*rest, ""]):
                if not (m := UPLOAD.fullmatch(w)):
                    continue
                kind, value = m["flag"] or m["long"], (m["rest"] or after) if m["flag"] else m["value"] if m["value"] is not None else after
                file = value if kind in ("T", "upload-file", "post-file", "body-file") else next(iter(re.findall(r"=[@<]([^;,]+)" if kind in ("F", "form") else r"^\w*@(.+)", value)), "")
                stdin |= file == "-"
                out += [path(file, x.at) or file] if file and file != "-" else []
        elif x.name in ("rclone", "gsutil", "aws", "gh", "croc", "wormhole"):
            out += [path(w, x.at) or w for a, w in itertools.pairwise(["", *rest]) if w[:1] in ("/", "~", ".") and not re.match(r"--?(?:i|key|identity|env|cert|config)", a)]
        elif code := coded(x):
            out += sent(code, x.at) if x.name in SHELLS else keys(code) if re.search(CODE_SENDS, code) else []
        if stdin:
            out += read([*x.before, Part([], x.at, [], x.reads, [], [])])
        if SENDS.fullmatch(x.name):
            out += read(x.inner) + [f for v, fs in held.items() for f in fs if any(re.search(rf"\$\{{?{v}\b", w) for w in rest)]
    if re.search(CODE_SENDS, code := outside(command)[1]):
        out += keys(code)
    return list(dict.fromkeys(out))


def his(path: str) -> bool:
    """在他的桌面、文稿、下载、图片、影片、音乐里，或者是装着这几个的；node_modules、缓存这样删了能再有的不算。"""
    p = path.rstrip("/").lower() + "/"
    return not JUNK.search(path) and any(p.startswith(f) or f.startswith(p) for f in (os.path.expanduser(f"~/{x}/").lower() for x in FOLDERS))


def keys(text: str) -> list[str]:
    return list(dict.fromkeys(m[0] for m in KEYS.finditer(bare(text))))


def sends(command: str) -> bool:
    return bool(SENDS.search(bare(command)))


def online(command: str) -> bool:
    return bool(re.search(rf"\b{FETCH}|https?://", bare(command), re.I))
