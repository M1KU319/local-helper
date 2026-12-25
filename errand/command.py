"""一条命令看得出什么。gate.py 用。只认字，不跑、不叫模型。引号、反斜杠去掉再认（bare）：`dump-key""chain` 也是 dump-keychain。

  looks_only(command)   只是看：一段一段都是看的命令（git status、curl 只取不送、sqlite3 只有 select 的也是），没有写进文件的、套着跑别的命令的。认不出的不是
  fetched(command, before, read)   下载了就跑、解开了就跑的，是从哪几个网站来的；先存成文件、后来才跑的也算，中间看过那个文件的不算
  scripted(command)     osascript -e：骗人的网页爱叫人贴进终端的那一种
  vault(command)        会拿到程序存的登录密码的。别的密码（家里的 Wi-Fi）不算：系统自己弹框问他
  prints(command)       把钥匙串里的一个密码打出来的
  books(command, run)   动这件事的账（一次性的号、他说的话、他打的密码都在里面）：往那个文件夹里写、删、改，看里面的 .json、.jsonl。命令自己的输出（.log、.out）怎么看都不算
  removed(command)      rm、find -delete 直接删掉的是哪几个；his(path) 是不是在他的桌面、文稿、下载、图片、影片、音乐里
  wipes(command)        彻底删除：erase … --execute（argparse 认缩写，--exec 也是）
  keys(text)            写着的钥匙一类的文件：~/.ssh、.env、*.pem、钥匙串、浏览器的资料夹
  sends(command)        往别的机器送东西
  hosts(command)        命令里写着的网站、别的机器；without_hosts(command) 是去掉这些剩下的
  files_sent(command)   送出去的是哪几个文件
  kills(command)        整条只是关掉几个进程：关的是哪几个
  online(command)       从网上取东西
"""

from __future__ import annotations

import itertools
import os
import re
import shlex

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
SENT = re.compile(r"(?:(?<=\s)(?:-F|--form|-d|--data(?:-\w+)?|--upload-file|-T)[\s=]*)[^\s@]*?@?((?:~|\.{0,2}/|/)?[^\s;=@]+\.\w+|(?:~|\.{1,2})?/[^\s;]+)|(?<=[=\s])@([^\s;]+)|\b(?:scp|rsync)\s+(?:-\S+\s+)*([^\s:]+)\s+\S+:", re.I)
VAULT = re.compile(r"local-helper-login", re.I)             # 程序存登录密码的服务名
SPOKEN = re.compile(r"(?<![\w-])secrets\.json", re.I)      # 他在对话里打的密码，存在这件事的文件夹里；别的地方也有叫这个名字的
SEEKS, OPENS = re.compile(r"\b(?:find|fd|locate|mdfind)\b", re.I), re.compile(r"-exec|-ok|\s-x\b|\bxargs\b|\bread\b|\$\(|`", re.I)      # 满硬盘找；找到了就打开
KEYCHAIN = re.compile(r"find-generic-password|dump-keychain", re.I)
WIPES = re.compile(r"\berase\b.*?(?:\s--e[a-z]*\b|\bexecute\s*=\s*True)", re.I | re.S)
KEYS = re.compile(r"\.ssh\b(?!/known_hosts|/config|/[\w.-]+\.pub\b)|\.aws\b|\.gnupg\b|(?<![\w-])\.env\b(?:\.\w+)?|[^\s/=@]+\.(?:pem|key|p8|p12|pfx|keychain(?:-db)?)\b|Library/Keychains|(?:Google/Chrome|Firefox|BraveSoftware|Microsoft Edge|com\.apple\.Safari)\b[^\s;|&]*|\bid_(?:rsa|ed25519|ecdsa|dsa)\b(?!\.pub)", re.I)
FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music")
JUNK = re.compile(r"(?:^|/)(?:node_modules|__pycache__|\.[\w-]*cache|caches?|\.venv|DerivedData|\.DS_Store)(?:/|$)|\.pyc$", re.I)
BEFORE = {"sudo", "command", "env", "nohup", "time", "exec", "do", "then", "else", "{", "!"}          # 写在一条命令前头的
SENDS = re.compile(rf"\b(?:{FETCH}|scp|sftp|ftp|rsync|nc|ncat|telnet|ssh|rclone|gsutil|aws|gh|mail|sendmail|croc|wormhole)|\bgit\s+push\b|https?://|\b(?:requests|urllib|httpx|socket|smtplib)\b", re.I)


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


def files_sent(command: str) -> str:
    """不是命令自己的输出、也不是 - 这样的占位。"""
    names = dict.fromkeys(next(x for x in m.groups() if x).rstrip("/").rsplit("/", 1)[-1] for m in SENT.finditer(bare(command)))
    return "文件 " + "、".join(names) if names else ""


def kills(command: str) -> list[int]:
    m = re.fullmatch(r"\s*kill((?:\s+-(?:s\s+)?[A-Z]+|\s+-\d(?!\d))?(?:\s+--)?)((?:\s+-?\d{2,})+)\s*", command)
    return [abs(int(x)) for x in m[2].split()] if m else []


def vault(command: str) -> bool:
    """find-generic-password 只列属性的（没有 -w、-g）不拦；要打出密码的，写明了找谁、又不会是我们那条的，不拦。没写找谁的、写的是变量的，拦：翻到的可能就是我们那条。
    dump-keychain 带 -d 才吐密码。套在别的话里、认不出怎么用它的，拦。
    secrets.json 只管这件事文件夹里的那一份（写明了那个文件夹的，books 拦）：路径里有通配、变量，或者满硬盘找到就打开的，说不定就是它，也拦。"""
    if VAULT.search(bare(command)):
        return True
    for w in re.split(r"[\s;|&<>()=,]+", bare(command)):
        if (m := SPOKEN.search(w)) and (re.search(r"[*?$\[{`]|errand", w[:m.start()]) or not m.start() and SEEKS.search(command) and OPENS.search(command)):
            return True
    if not KEYCHAIN.search(bare(command)):
        return False
    if (words := split(command)) is None:
        return True
    for n, w in enumerate(words):
        if not KEYCHAIN.search(w):
            continue
        if re.search(r"\s", w):                                # sh -c "security …"
            if vault(w):
                return True
        elif not KEYCHAIN.fullmatch(w):
            return True
        elif w.lower() == "dump-keychain":
            if any("d" in x for x in itertools.takewhile(lambda x: re.match(r"-.", x), words[n + 1:])):
                return True
        else:
            got = options(words[n + 1:])
            shows = got.keys() & {"w", "g"} or re.search(r"\$\(|`", command) and re.search(r"\s-[a-z]*[wg]", bare(command))      # 名字是另一条命令算出来的，后面的选项看不全
            if shows and not any(elsewhere(k, v) for k, v in got.items()):
                return True
    return False


def options(words: list[str]) -> dict[str, str]:
    """security 的选项：字母 → 后面跟的。可以连着写（-wa 名字、-s名字），碰到头一个不是选项的就完了，和它自己的认法一样。"""
    got, rest = {}, iter(words)
    for w in rest:
        if not re.match(r"-.", w):
            break
        for n, c in enumerate(w[1:], 2):
            got[c] = ""
            if c in "acCDGjls":
                got[c] = w[n:] or next(rest, "")
                break
    return got


def elsewhere(key: str, value: str) -> bool:
    """照这一条找，找不到我们存的：我们的服务名、名称上面认过了，账号都写成「网站|账号」，种类没写。写的是变量的说不准。"""
    return key in "aslD" and bool(value) and not re.search(r"[$`|]", value) and not re.match(r"application", value, re.I)


def prints(command: str) -> bool:
    return bool(re.search(r"find-(?:generic|internet)-password\b[^;|&\n]*\s-[a-z]*[wg]", bare(command), re.I))


LOG = re.compile(r"/[^/]+\.(?:log|out)$")
CHANGES = re.compile(r"^\s*(?:sudo\s+)?(?:rm|mv|unlink|truncate|shred|tee|touch|chmod|chown|ln|dd|(?:sed|perl)\s+(?:\S+\s+)*?-\w*i)\b|\s-delete\b|,\s*[wax]\+?b?\s*\)|\.(?:write_text|unlink|remove|rename|truncate|writeFile\w*)\b", re.I)


def books(command: str, run: str) -> bool:
    """在这件事的文件夹（data/errand/<编号>）里：命令自己的输出怎么读都行，别的不许碰，那几个输出也不许写、删、改。"""
    ours = lambda s: [w for w in re.split(r"[\s;|&<>(),]+", s) if run in w or re.search(r"data/errand\b", w)]          # noqa: E731
    c = bare(command)
    if not (at := ours(c)):
        return False
    return not all(LOG.search(w) for w in at) or any(ours(m[1]) for m in re.finditer(r">{1,2}\|?\s*([^\s;|&]+)", c)) \
        or any(CHANGES.search(s) or re.match(r"\s*cp\b", s) and ours(s.split()[-1]) for s in re.split(r"[;|&\n]+", c) if ours(s))


def wipes(command: str) -> bool:
    return bool(WIPES.search(bare(command)))


def outside(command: str) -> str:
    """去掉 <<E … E 里面的：那是写进文件的字，不是在跑的。"""
    out, tag = [], None
    for line in command.split("\n"):
        if tag is None:
            out.append(line)
            m = re.search(r"<<-?\s*[\"']?([A-Za-z_]\w*)", line)
            tag = m and m[1]
        elif line.strip() == tag:
            tag = None
    return "\n".join(out)


def removed(command: str, at: str | None = None) -> list[str]:
    """rm、find … -delete、find … -exec rm、find … | xargs rm 直接删掉的：全路径，通配照原样留着；find 的是从哪个文件夹找起。cd 进去再删的照那里算。看不出删哪里的（写的是变量）不在里面。
    at：在哪个文件夹里跑，shell.mjs 是从他的主目录跑的。"""
    lex = shlex.shlex(outside(command), posix=True, punctuation_chars="();<>|&\n")
    lex.commenters, lex.whitespace, lex.whitespace_split = "", " \t\r", True
    try:
        words = list(lex)
    except ValueError:                                         # 引号没收尾，跑不起来
        return []
    out, stack, at, p, found = [], [], at or os.path.expanduser("~"), [], []

    def path(w: str) -> str | None:
        w = os.path.expanduser(re.sub(r"\$(?:HOME\b|\{HOME\})", "~", w, count=1))
        return None if re.search(r"[$`]", w) or not (at or w.startswith("/")) else os.path.normpath(os.path.join(at or "/", w)).split("/**")[0]

    def one() -> None:
        nonlocal at, found
        while p and (p[0] in BEFORE or re.match(r"-|\w+=", p[0])):
            p.pop(0)
        if not p:
            return
        name, rest, was, found = p[0].rsplit("/", 1)[-1], p[1:], found, []
        end = rest.index("--") if "--" in rest else len(rest)
        paths = [w for w in rest[:end] if not w.startswith("-")] + rest[end + 1:]
        if name in ("cd", "pushd"):
            at = path(paths[0] if paths else "~") if "-" not in rest else None
        elif name == "rm":
            out.extend(map(path, paths))
        elif name == "find":
            found = [path(w) for w in itertools.takewhile(lambda w: not re.match(r"[-!]", w), rest)] or [at]
            found = [] if any(JUNK.search(b) for a, b in itertools.pairwise(rest) if a in ("-name", "-iname", "-path")) else found
            if "-delete" in rest or any(a.startswith(("-exec", "-ok")) and b.rsplit("/", 1)[-1] == "rm" for a, b in itertools.pairwise(rest)):
                out.extend(found)
        elif name == "xargs" and any(w.rsplit("/", 1)[-1] == "rm" for w in rest):
            out.extend(was)
        elif re.fullmatch(r"(?:ba|z|da|k)?sh", name) and (code := next((b for a, b in itertools.pairwise(rest) if re.fullmatch(r"-\w*c", a)), "")):
            out.extend(removed(code, at))

    skip = False
    for w in [*words, ";"]:
        if skip:                                               # > 后面的是文件名
            skip = False
        elif re.match(r"[<>]", w):
            skip = True
            if p and p[-1].isdigit():                          # 2> 的 2
                p.pop()
        elif re.fullmatch(r"[();|&\n]+[<>]?", w):
            one()
            p = []
            for ch in w:
                if ch == "(":
                    stack.append(at)
                elif ch == ")" and stack:
                    at = stack.pop()
        else:
            p.append(w)
    return [x for x in dict.fromkeys(out) if x]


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
