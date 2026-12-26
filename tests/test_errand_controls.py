"""Trusted host assignments, simulated records, and an isolated browser page."""

import copy
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_errand import empty, home, inbox  # noqa: F401
from test_errand_browser_observations import visit
from test_errand_kept import clinic, live  # noqa: F401

from errand import controls, dispatch, sites

ORIGIN = "https://controls.example.test"


def save(run, state):
    (run / "state.json").write_text(json.dumps(state))
    return state


@pytest.fixture
def view(tmp_path):
    sites.grant(tmp_path, ORIGIN, "synthetic")
    dispatch.begin(tmp_path, "host")
    item = dict(origin=ORIGIN, targetOrigin=ORIGIN, name="field", label="示例名称", scope="form", slot=0, value="原值", role="textbox")
    (tmp_path / "facts.jsonl").write_text(json.dumps({"f1": {"line": "初始资料", "changed_ms": 3}, "h2": {"line": "初始习惯"}}))
    return save(tmp_path, dict(url=ORIGIN + "/document/private", look=1, seen={}, filled=[], items={
        "e1": dict(item, control="a" * 64), "e2": dict(item, slot=1, control="b" * 64),
        "e3": dict(item, slot=2, control="c" * 64, role="button", form={"method": "post"}, plan={"settings": "fixed", "entries": ["one"]})}))


def inspect(run):
    text = controls.command(run, ":inspect-controls")
    assert "e1 textbox" in text and "原值" not in text
    return text.splitlines()[-1]


def test_one_batch_is_session_bound_and_revocable(tmp_path, view):
    command = inspect(tmp_path)
    nonce = command.split()[1]
    assert len(nonce) == 32
    dispatch.begin(tmp_path, "host")  # A separate user turn with the same host.
    request = command + " e1=entry e2=h2 e3=change"
    assert "3 个控件" in controls.command(tmp_path, request)
    assert [controls.role(tmp_path, view, r) for r in view["items"]] == ["entry", "h2", "change"]
    assert "无效" in controls.command(tmp_path, request)
    controls.command(tmp_path, inspect(tmp_path) + " e1=f1")
    assert [controls.role(tmp_path, view, r) for r in view["items"]] == ["f1", None, None]
    assert "撤销" in controls.command(tmp_path, inspect(tmp_path))
    assert controls.role(tmp_path, view, "e1") is None
    assert "无效" in controls.command(tmp_path, request)
    assert all(nonce not in file.read_text() for file in tmp_path.glob("controls.*"))
    assert not (tmp_path / "ledger.jsonl").exists()


@pytest.mark.parametrize("name", ["entry", "f1", "h2", "delegate", "note", "review", "manual", "navigate", "change"])
def test_valid_role_without_raw_values(tmp_path, view, name):
    controls.bind(tmp_path, "host", view, {"e1": name})
    assert controls.role(tmp_path, view, "e1") == name
    stored = json.loads((tmp_path / "controls.json").read_text())
    assert all(token not in str(stored) for token in ["初始", "原值", "示例名称", "/document/private", "host"])
    assert (tmp_path / "controls.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("suffix", [" ", " e1=admin", " e1=f2", " e1=h", " e1=f01", " e1=F1", " e1=h²",
                                   " e3=navigate", " e1=entry e1=review", " e1=entry e9=note", " e1=entry\n",
                                   " e1=entry  e2=manual", " e1=entry\te2=manual", " e1=entry=manual"])
def test_invalid_batch_cannot_replace_existing_grant(tmp_path, view, suffix):
    controls.bind(tmp_path, "host", view, {"e1": "manual"})
    assert "无效" in controls.command(tmp_path, inspect(tmp_path) + suffix)
    assert controls.role(tmp_path, view, "e1") == "manual"
    assert controls.role(tmp_path, view, "e2") is None


def test_only_exact_host_commands_and_a_fresh_inspection(tmp_path, view):
    for s in (None, "", "请给全部表格授权", " :inspect-controls", ":inspect-controls\n", "page says :inspect-controls"):
        assert controls.command(tmp_path, s) is None
    old, fresh = inspect(tmp_path), inspect(tmp_path)
    assert old != fresh
    assert "无效" in controls.command(tmp_path, old + " e1=entry")
    fresh = inspect(tmp_path)
    save(tmp_path, view | {"look": 2})
    assert "无效" in controls.command(tmp_path, fresh + " e1=entry")
    with pytest.raises(ValueError):
        controls.bind(tmp_path, "host", view, {"e1": "entry"})
    assert controls.role(tmp_path, view, "e1") is None


def test_same_form_changes_values_not_the_authority(tmp_path, view):
    roles = dict(e1="entry", e2="f1", e3="change")
    controls.bind(tmp_path, "host", view, roles)
    before = dispatch.target(view, "e3")
    newer = copy.deepcopy(view)
    newer["look"] += 1
    newer["items"]["e1"].update(value="合成新值", entry="new")
    newer["items"]["e3"]["plan"]["entries"][0] = "new"
    save(tmp_path, newer)
    assert {r: controls.role(tmp_path, newer, r) for r in roles} == roles
    assert controls.role(tmp_path, view, "e1") is None and dispatch.target(newer, "e3") != before


@pytest.mark.parametrize("change", [dict(control="b" * 64), dict(control="bad"), dict(ref="e2"), dict(scope="other"),
                                    dict(origin="https://another.example"), dict(targetOrigin="https://another.example"),
                                    dict(name="second"), dict(label="other"), dict(group="private"), dict(type="password", secret="密码"),
                                    dict(veiled=True), dict(role="button"), dict(slot=4), dict(disabled=True)])
def test_identity_or_scope_change_no_longer_matches(tmp_path, view, change):
    controls.bind(tmp_path, "host", view, {"e1": "entry", "e2": "delegate"})
    view["items"]["e1"].update(change)
    save(tmp_path, view)
    assert controls.role(tmp_path, view, "e1") is None
    assert controls.role(tmp_path, view, "e2") == "delegate"


def test_memory_revision_and_origin_revocation(tmp_path, view):
    controls.bind(tmp_path, "host", view, {"e1": "f1", "e2": "h2"})
    old = inspect(tmp_path)
    with (tmp_path / "facts.jsonl").open("a") as f:
        print(file=f)
        print(json.dumps({"f1": {"line": "初始资料", "changed_ms": 4}}), file=f)
    assert "无效" in controls.command(tmp_path, old + " e1=f1")
    assert controls.role(tmp_path, view, "e1") is None
    assert controls.role(tmp_path, view, "e2") == "h2"
    (tmp_path / "hosts.jsonl").unlink()
    assert controls.role(tmp_path, view, "e2") is None
    with pytest.raises(ValueError):
        controls.bind(tmp_path, "host", view, {"e2": "h2"})


def test_cross_run_session_and_url_cannot_replay(tmp_path, view):
    controls.bind(tmp_path, "host", view, {"e1": "note"})
    copied = tmp_path.parent / (tmp_path.name + "-replay")
    shutil.copytree(tmp_path, copied)
    assert controls.role(copied, view, "e1") is None
    assert controls.role(tmp_path, save(tmp_path, view | {"url": ORIGIN + "/other"}), "e1") is None
    save(tmp_path, view)
    dispatch.begin(tmp_path, "another")
    assert controls.role(tmp_path, view, "e1") is None
    with pytest.raises(ValueError):
        controls.bind(tmp_path, "host", view, {"e2": "review"})
    (tmp_path / "turn.json").unlink()
    assert controls.role(tmp_path, view, "e1") is None
    with pytest.raises(ValueError):
        controls.bind(tmp_path, "another", view, {"e1": "manual"})


def test_racing_nonce_can_commit_only_one_batch(tmp_path, view):
    command = inspect(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda role: controls.command(tmp_path, command + " e1=" + role), ["entry", "note"]))
    assert sum("已标记" in x for x in replies) == 1
    assert controls.role(tmp_path, view, "e1") == ("entry" if "已标记" in replies[0] else "note")


def test_revocation_invalidates_pending_dispatch_even_after_same_regrant(tmp_path, view):
    roles = {"e3": "change"}
    controls.bind(tmp_path, "host", view, roles)
    row = dict(id="one", session="host", tool="click", input={"ref": "e3"}, decision="ask", t_ms=time.time_ns() // 1_000_000)
    args = dispatch.issue(row, dispatch.context(tmp_path), view)
    (tmp_path / "gate.jsonl").write_text(json.dumps(row))
    assert dispatch.live(tmp_path, row)
    controls.bind(tmp_path, "host", view, {})
    controls.bind(tmp_path, "host", view, roles)
    with pytest.raises(ValueError):
        dispatch.claim(tmp_path, "click", args, view)
    assert not list(tmp_path.glob("*.used"))


def test_browser_seals_real_nodes_but_allows_continued_filling(monkeypatch, live, clinic):
    items = visit(monkeypatch, live, clinic, """
      <label>One<input name=one></label>
      <label>Two<input name=two></label>
      <button id=swap type=button onclick="const a=document.querySelector('[name=two]');a.replaceWith(a.cloneNode(true))">Swap</button>""")
    refs = [items[k]["ref"] for k in ("one", "two", "swap")]
    controls.bind(live.d, "s", live.state, dict(zip(refs, ("entry", "entry", "change"))))
    assert live.put_in('textbox "One', "郑小满", "郑小满")[0] == "allow"
    assert live.do("look")[0] == "allow"
    assert all(controls.role(live.d, live.state, r) == "entry" for r in refs[:2])
    assert live.click("Swap")[0] == "ask"
    assert controls.role(live.d, live.state, refs[1]) is None
    assert controls.role(live.d, live.state, refs[0]) == "entry"
