"""Real browser.mjs, isolated WebView and loopback-only synthetic DOM."""

from test_errand import empty, home, inbox  # noqa: F401
from test_errand_kept import Clinic, clinic, live  # noqa: F401


def visit(monkeypatch, live, clinic, markup):
    monkeypatch.setattr(Clinic, "page", lambda self, step: markup)
    assert live.do("open", url=clinic)[0] == "allow"
    return {item["name"]: item for item in live.state["items"].values() if item.get("name")}


def test_observe_options_and_required_flags(monkeypatch, live, clinic):
    items = visit(monkeypatch, live, clinic, """
      <label>Plan *<select name=plan><option value=a selected>Choose carefully</option></select></label>
      <label>方案＊<select name=project><option value=b selected>请选择工作组</option></select></label>
      <label>Note *<input name=note></label>
      <label>Site<select name=site required><option value="">No value</option></select></label>
      <label>Country<input name=country aria-required=true></label>
      <div role=combobox id=slot aria-label=Slot aria-expanded=false aria-controls=slots>Choose a slot</div>
      <ul role=listbox id=slots><li role=option aria-selected=true>Morning</li></ul>
      <div role=combobox id=unknown aria-label=Unknown aria-expanded=false>未核验的展示标题</div>""")
    assert items["plan"]["value"] == "Choose carefully" and not items["plan"]["required"]
    assert items["project"]["value"] == "请选择工作组" and not items["project"]["required"]
    assert not items["note"]["required"]
    assert items["site"]["value"] == "" and items["site"]["required"] and items["country"]["required"]
    assert items["slot"]["value"] == "Morning"
    assert items["unknown"]["value"] == "" and any(c.get("blind") for c in live.state["seen"].values() if c["ref"] == items["unknown"]["ref"])


def test_secrets_never_enter_page_evidence_or_run_files(monkeypatch, live, clinic):
    items = visit(monkeypatch, live, clinic, """
      <label>Key<input name=key type=password value=FAKE_Secr3t_004></label>
      <label>Entry<input name=ephemeral autocomplete="section-blue ONE-TIME-CODE" value=FAKE_Secr3t_005></label>
      <label>Details<input name=payment autocomplete="section-red billing cc-number" value=FAKE_Secr3t_006></label>
      <label>验证码<input name=fallback value=FAKE_Secr3t_007></label>
      <label>Token<input name=new autocomplete="section-x NEW-PASSWORD" value=FAKE_Secr3t_008></label>
      <label>Normal<input name=normal autocomplete="section-x email" value=shown@example.test></label>
      <label>Details<textarea name=extra autocomplete="one-time-code">FAKE_Secr3t_009</textarea></label>""")
    assert "FAKE_Secr3t" not in live.shown
    assert all(b"FAKE_Secr3t" not in p.read_bytes() for p in live.d.rglob("*") if p.is_file())
    assert {name: item["secret"] for name, item in items.items()} == {
        "key": "密码", "ephemeral": "验证码", "payment": "银行卡", "fallback": "验证码", "new": "密码", "normal": None, "extra": "验证码"}
    assert items["normal"]["value"] == "shown@example.test"
    assert all(i["value"] == "（已填）" for i in items.values() if i["secret"])
    assert live.do("fill", ref=items["ephemeral"]["ref"], value="123", basis="guess", source="示例")[0] == "deny"
    assert "要你自己来的：Entry" in live.hook("Stop")["systemMessage"]


def test_credential_echoes_do_not_get_recorded_in_public_text(monkeypatch, live, clinic):
    items = visit(monkeypatch, live, clinic, """
      <h1>Check FAKE_Credential_010</h1>
      <input aria-label="Check FAKE_Credential_010" name=ephemeral autocomplete="one-time-code" value="FAKE_Credential_010">
      <p>Check again FAKE_Credential_010</p>""")
    assert items["ephemeral"]["secret"] == "验证码"
    assert "Check again" in live.shown and "FAKE_Credential_010" not in live.shown
    assert all(b"FAKE_Credential_010" not in p.read_bytes() for p in live.d.rglob("*") if p.is_file())


def test_credential_echoes_in_other_controls_are_not_reusable(monkeypatch, live, clinic):
    from test_errand import Model
    items = visit(monkeypatch, live, clinic, """
      <input name=otp autocomplete="one-time-code" value="FAKE_Credential_011">
      <input name=ordinary value="prefix FAKE_Credential_011">
      <select name=other><option value=one>FAKE_Credential_011</option></select>
      <a href="/help?q=FAKE_Credential_011">Help</a>""")
    assert "FAKE_Credential_011" not in live.shown
    assert all(b"FAKE_Credential_011" not in p.read_bytes() for p in live.d.rglob("*") if p.is_file())
    assert items["ordinary"]["secret"] and items["other"]["secret"] and items["other"]["options"] is None
    live.hook("Stop")
    assert all("FAKE_Credential_011" not in p for p in Model.prompts)
