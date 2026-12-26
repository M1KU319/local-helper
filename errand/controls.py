"""Host-only field assignments. These classify the current controls, never approve dispatch."""

from __future__ import annotations

import fcntl
import json
import secrets
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from tempfile import NamedTemporaryFile

if __package__:
    from . import dispatch, sites
else:
    import dispatch
    import sites


ROLES = {"entry", "delegate", "note", "review", "manual", "navigate", "change"}
STATE = "controls.json"
PENDING = "controls.pending"


@contextmanager
def _lock(run: Path):
    with (run / "controls.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _write(path: Path, data: dict) -> None:
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f)
    Path(f.name).replace(path)


def _rows(run: Path, name: str) -> list[dict]:
    path = run / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


def _current(run: Path):
    session = json.loads((run / "turn.json").read_text())["session"]
    state = json.loads((run / "state.json").read_text())
    origin = sites.origin(state["url"])
    grants = [r for r in _rows(run, "hosts.jsonl") if origin and r.get("origin") == origin]
    if not isinstance(session, str) or not session or not grants or not isinstance(state["items"], dict):
        raise ValueError("没有已授权的当前页面")
    scope = dispatch.digest([str(run.resolve()), session, state["url"], grants])
    return session, state, scope


def _binding(run: Path, state: dict, scope: str, ref: str, role: str) -> str:
    if not (isinstance(ref, str) and ref.isascii() and ref.isidentifier() and isinstance(role, str)):
        raise ValueError("无效控件或角色")
    item = state["items"][ref]
    control = item["control"]
    if not (isinstance(control, str) and len(control) == 64 and all(c in "0123456789abcdef" for c in control)
            and item.get("ref", ref) == ref and item.get("origin") and sites.origin(item["origin"]) == item["origin"]):
        raise ValueError("无法核验控件")
    if role != "manual" and (item.get("secret") or item.get("veiled") or item.get("type") == "file"):
        raise ValueError("受保护控件只允许本人操作")
    if role == "navigate" and item.get("form") and item["form"].get("method") != "get":
        raise ValueError("此控件不支持浏览权限")
    source = None
    if role not in ROLES:
        if not (role[:1] in ("f", "h") and role[1:].isascii() and role[1:].isdecimal() and not role[1:].startswith("0")):
            raise ValueError("未知角色")
        source = next((row[role] for row in reversed(_rows(run, "facts.jsonl")) if role in row), None)
        if not isinstance(source, dict) or not source.get("line"):
            raise ValueError("尚未读取这个来源")
    # The browser's control digest covers node identity and stable declarations. Entry
    # includes mutable values and belongs to dispatch.target, never to this assignment.
    keys = ("control", "origin", "targetOrigin", "host", "scope", "slot", "role", "type", "label", "name", "group",
            "options", "choice", "required", "readonly", "disabled", "secret", "veiled", "href", "path", "form", "opens")
    declaration = {k: item.get(k) for k in keys}
    return dispatch.digest([scope, ref, declaration, (item.get("plan") or {}).get("settings"), role, source])


def _replace(run: Path, state: dict, scope: str, roles: dict[str, str]) -> None:
    bindings = {ref: [role, _binding(run, state, scope, ref, role)] for ref, role in roles.items()}
    (run / PENDING).unlink(missing_ok=True)
    # Rotating even an empty batch invalidates every pending dispatch on revocation.
    _write(run / STATE, {"revision": secrets.token_hex(16), "bindings": bindings})


def bind(run: Path, session: str, state: dict, roles: dict[str, str]) -> None:
    """A trusted host may replace the complete batch for its own current snapshot."""
    try:
        with _lock(run):
            actual, current, scope = _current(run)
            if session != actual or state != current or not isinstance(roles, dict):
                raise ValueError
            _replace(run, current, scope, roles)
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as e:
        raise ValueError("控件授权失败，请重新查看当前页面") from e


def role(run: Path, state: dict, ref: str) -> str | None:
    """Revalidate even in the same session. Never grant authority on missing evidence."""
    try:
        with _lock(run):
            _, current, scope = _current(run)
            if current == state:
                name, digest = json.loads((run / STATE).read_text())["bindings"][ref]
                if digest == _binding(run, current, scope, ref, name):
                    return name
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        pass
    return None


def _inspect(state: dict, nonce: str) -> str:
    lines = [f"当前页面 {sites.origin(state['url'])}。以下为网页提供的控件名称。"]
    for ref, item in state["items"].items():
        if ref.isascii() and ref.isidentifier() and item.get("control"):
            label = "（本人操作）" if item.get("secret") or item.get("veiled") else item.get("label") or item.get("text") or ""
            source = sites.origin(item.get("origin")) or "未核验"
            destination = sites.origin(item.get("targetOrigin")) or "未核验"
            lines.append(f"{ref} {item['role']} {label!r}  {source} → {destination}")
    lines.extend(["在下行后用空格逐项追加 e1=entry 这样的标记。新清单替换前一批，空清单撤销全部。",
                  "可用 entry、f编号、h编号、delegate、note、review、manual、navigate、change。提交仍须单独确认。",
                  f":controls {nonce}"])
    return "\n".join(lines)


class Command(Enum):
    INSPECT = ":inspect-controls"
    ASSIGN = ":controls"
    DESTINATION = ":destination"


def command(run: Path, submitted: str | None) -> str | None:
    """Accept one literal, space-delimited host frame. Never parse expanded paste or tool text."""
    if not isinstance(submitted, str):
        return None
    name, separator, arguments = submitted.partition(" ")
    try:
        operation = Command(name)
    except ValueError:
        return None
    if operation is Command.INSPECT and separator:
        return None
    if operation is Command.DESTINATION:
        if __package__:
            from . import submission
        else:
            import submission
        if submission.held(run) or not sites.origin(arguments):
            return "地址无效或本任务已暂停提交，未增加导航授权。"
        sites.designate(run, arguments)
        return "已指定本次任务的浏览地址，跨站仍须核验。"
    try:
        with _lock(run):
            _, state, scope = _current(run)
            pending = run / PENDING
            sources = _rows(run, "facts.jsonl")
            if operation is Command.INSPECT:
                nonce = secrets.token_hex(16)
                _write(pending, {"challenge": dispatch.digest([nonce, scope, state, sources])})
                return _inspect(state, nonce)
            nonce, *assignments = arguments.split(" ")
            expected = json.loads(pending.read_text())["challenge"]
            pending.unlink()
            if not secrets.compare_digest(expected, dispatch.digest([nonce, scope, state, sources])):
                raise ValueError
            roles = {}
            for assignment in assignments:
                ref, name = assignment.split("=")
                if ref in roles:
                    raise ValueError
                roles[ref] = name
            _replace(run, state, scope, roles)
            return f"已标记 {len(roles)} 个控件，仍需逐次核对操作。" if roles else "已撤销本任务的控件授权。"
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        return "控件命令无效或页面已经变化。请重新执行 :inspect-controls。"
