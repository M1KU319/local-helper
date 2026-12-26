"""An origin grant belongs to one task. Only parse an explicit host target, never the conversation."""
from __future__ import annotations

import hashlib
import json
import os
import socket
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit


def origin(url: str) -> str | None:
    try:
        if not url or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url):
            return None
        address = urlsplit(url)
        if address.scheme not in {"http", "https"} or not address.hostname or address.username is not None:
            return None
        host = address.hostname
        if not host.isascii() or "%" in host:
            return None
        host = f"[{host}]" if ":" in host else host
        default = 443 if address.scheme == "https" else 80
        port = f":{address.port}" if address.port not in (None, default) else ""
        return f"{address.scheme}://{host}{port}"
    except ValueError:
        return None


def _address(url: str) -> str:
    parsed = urlsplit(url)
    return hashlib.sha256(json.dumps([origin(url), parsed.path or "/", parsed.query, parsed.fragment]).encode()).hexdigest()


def designate(run: Path, url: str) -> None:
    """A reviewed navigation target is separate from an origin grant."""
    if not origin(url):
        raise ValueError("无法核验网址")
    with (run / "hosts.jsonl").open("a") as f:
        print(json.dumps({"address": _address(url)}), file=f)


def designated(run: Path, url: str) -> bool:
    path = run / "hosts.jsonl"
    key = _address(url)
    return path.is_file() and any(json.loads(r).get("address") == key for r in path.read_text().splitlines())


def grant(run: Path, url: str, source: str) -> None:
    if site := origin(url):
        with (run / "hosts.jsonl").open("a") as f:
            print(json.dumps({"origin": site, "source": source, "address": _address(url)}), file=f)


def channel(route: str) -> Path:
    if not isinstance(route, str) or len(route) != 32 or any(c not in "0123456789abcdef" for c in route):
        raise ValueError
    return Path("/tmp", "lh-form-" + route, "address")


def destination(item: dict) -> str:
    """Read the current form address without persisting a query or accepting a browser-supplied verdict."""
    plan = item["plan"]
    ref = plan["address"]
    base = item["targetOrigin"] + item["form"]["path"]
    if ref is None:
        return base
    path = channel(ref["route"])
    if not isinstance(ref["digest"], str) or len(ref["digest"]) != 64 or any(c not in "0123456789abcdef" for c in ref["digest"]):
        raise ValueError
    for p, mode in [(path.parent, stat.S_IFDIR | 0o700), (path, stat.S_IFSOCK | 0o600)]:
        info = p.lstat()
        if info.st_uid != os.getuid() or info.st_mode != mode:
            raise ValueError
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(1.5)
        client.connect(str(path))
        client.sendall(ref["digest"].encode("ascii"))
        with client.makefile("rb") as f:
            data = f.read(65537)
    if not data or len(data) > 65536 or hashlib.sha256(plan["settings"].encode() + data).hexdigest() != ref["digest"]:
        raise ValueError
    url = data.decode("ascii")
    if origin(url) != item["targetOrigin"] or urlsplit(url).path != item["form"]["path"]:
        raise ValueError
    return url


if __name__ == "__main__":
    grant(Path(os.environ["ERRAND_RUN"]), sys.argv[1], "startup")
