"""An origin grant belongs to one task. Only parse an explicit host target, never the conversation."""
from __future__ import annotations

import json
import os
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


def grant(run: Path, url: str, source: str) -> None:
    if site := origin(url):
        with (run / "hosts.jsonl").open("a") as f:
            print(json.dumps({"origin": site, "source": source}), file=f)


if __name__ == "__main__":
    grant(Path(os.environ["ERRAND_RUN"]), sys.argv[1], "startup")
