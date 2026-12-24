"""一条命令看得出什么。gate.py 用。只认字，不跑、不叫模型。引号、反斜杠去掉再认（bare）：`dump-key""chain` 也是 dump-keychain。

  looks_only(command)   只是看：一段一段都以看的命令开头，没有写进文件的、套着跑别的命令的。认不出的不是
  fetched(command)      下载了就跑、解开了就跑的：curl … | sh、bash -c "$(curl …)"、base64 -d | sh
  pasted(command)       骗人的网页叫人贴进终端的那几种：上面这些，和 osascript -e
  vault(command)        会拿到程序存的登录密码的。别的密码（家里的 Wi-Fi）不算：系统自己弹框问他
  prints(command)       把钥匙串里的一个密码打出来的
  books(command, run)   动这件事的账（一次性的号、他说的话、他打的密码都在里面）；看这次命令自己的输出不算
  wipes(command)        彻底删除：erase … --execute（argparse 认缩写，--exec 也是）
  keys(text)            写着的钥匙一类的文件：~/.ssh、.env、*.pem、钥匙串、浏览器的资料夹
  sends(command)        往别的机器送东西
  online(command)       从网上取东西
"""

from __future__ import annotations

import itertools
import re
import shlex

LOOK = {"ls", "cat", "head", "tail", "grep", "rg", "find", "stat", "file", "wc", "pwd", "date", "mdfind", "mdls", "shasum", "diff", "du", "df", "which", "echo"}
RUNS = re.compile(r"-(?:exec(?:dir)?|ok(?:dir)?|delete|fprint\w*|fls)|--(?:pre|hostname-bin)(?:=.*)?")                                      # find、rg 里会动手的几样
SHELL = r"(?:\S*/)?(?:ba|z|da|k|c|tc|fi)?sh\b|(?:\S*/)?(?:python|perl|ruby|node|php|osascript|swift)[\d.]*\b(?!\s+-[a-z]*[cmenpr]\b)"      # 带 -c、-m、-e 的，跑的是命令里写的，下载来的只是给它看的
FETCH = r"(?:curl|wget|fetch|https?|aria2c|nscurl)\b"
FETCHED = re.compile(rf"\b{FETCH}[^;&]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:env\s+)?(?:{SHELL})|\b(?:{SHELL}|eval|source)[^;|&]*(?:\$\(|`|<\()\s*{FETCH}|\b(?:base64|openssl|xxd|gunzip|uudecode)\b[^;&]*\|\s*(?:sudo\s+)?(?:{SHELL})"
                     rf"|\b(?:{SHELL}|eval)[^;|&]*(?:\$\(|`)[^)`]*\bbase64\b|\b{FETCH}[^;&|]*\s(?:-o|-O|--output)\S*\s*(\S+).*?(?:;|&&|\n)\s*(?:sudo\s+)?(?:{SHELL}|chmod\s+\S*x\S*)\s+\S*\1", re.I | re.S)
VAULT = re.compile(r"local-helper-login|secrets\.json", re.I)             # 程序存登录密码的服务名；他在对话里打的密码
KEYCHAIN = re.compile(r"find-generic-password|dump-keychain", re.I)
WIPES = re.compile(r"\berase\b.*?(?:\s--e[a-z]*\b|\bexecute\s*=\s*True)", re.I | re.S)
KEYS = re.compile(r"\.ssh\b(?!/known_hosts|/config|/[\w.-]+\.pub\b)|\.aws\b|\.gnupg\b|(?<![\w-])\.env\b(?:\.\w+)?|[^\s/=@]+\.(?:pem|key|p8|p12|pfx|keychain(?:-db)?)\b|Library/Keychains|(?:Google/Chrome|Firefox|BraveSoftware|Microsoft Edge|com\.apple\.Safari)\b[^\s;|&]*|\bid_(?:rsa|ed25519|ecdsa|dsa)\b(?!\.pub)", re.I)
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
    if re.search(r"[>`\n]|\$\(|<\(", command) or (words := split(command)) is None:
        return False
    parts: list[list[str]] = [[]]
    for w in words:
        if re.fullmatch(r"[|&;()<>]+", w):
            if w not in ("|", "||", "&&", ";"):
                return False
            parts.append([])
        else:
            parts[-1].append(w)
    return all(p and p[0] in LOOK and not any(RUNS.fullmatch(x) for x in p) for p in parts)


def fetched(command: str) -> bool:
    return bool(FETCHED.search(bare(command)))


def pasted(command: str) -> bool:
    return fetched(command) or bool(re.search(r"\bosascript\b.*\s-e\b", bare(command), re.S))


def vault(command: str) -> bool:
    """find-generic-password 只列属性的（没有 -w、-g）不拦；要打出密码的，写明了找谁、又不会是我们那条的，不拦。没写找谁的、写的是变量的，拦：翻到的可能就是我们那条。
    dump-keychain 带 -d 才吐密码。套在别的话里、认不出怎么用它的，拦。"""
    if VAULT.search(bare(command)):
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


def books(command: str, run: str) -> bool:
    """这件事的文件夹（data/errand/<编号>）里，只许看命令自己的输出：写明了是哪个文件的、扩展名是 .log、.out 的。"""
    at = [w for w in re.split(r"[\s;|&<>()]+", bare(command)) if run in w or re.search(r"data/errand\b", w)]
    return bool(at) and not (looks_only(command) and all(re.search(r"/[^/*?\[{]+\.(?:log|out)$", w) for w in at))


def wipes(command: str) -> bool:
    return bool(WIPES.search(bare(command)))


def keys(text: str) -> list[str]:
    return list(dict.fromkeys(m[0] for m in KEYS.finditer(bare(text))))


def sends(command: str) -> bool:
    return bool(SENDS.search(bare(command)))


def online(command: str) -> bool:
    return bool(re.search(rf"\b{FETCH}|https?://", bare(command), re.I))
