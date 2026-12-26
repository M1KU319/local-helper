"""Mutants are in-memory source files. Never import the inspected modules."""
import pytest

from scripts.check_boundaries import analyze, inspect

KERNEL = "local_helper/secretary/kernel.py"


def hard(files):
    return {f.rule for f in analyze(files) if f.rule != "REVIEW"}


@pytest.mark.parametrize("expr", [
    "import re as patterns",
    "from regex import fullmatch as allows",
    "from re2 import *",
    "import importlib\nimportlib.import_module('re')",
    "getattr(__import__('regex'), 'search')('ok', value)",
    "if True:\n def hidden(x):\n  from re import search\n  return search('yes', x)",
])
def test_core_rejects_regex(expr):
    assert "CORE_REGEX" in hard({KERNEL: expr})


@pytest.mark.parametrize("path", [KERNEL, "local_helper/secretary/authority.py", "local_helper/runtime.py",
                                  "local_helper/kernel/dispatch.py", "new/authority_rules.py",
                                  "local_helper/secretary/catalog.py", "local_helper/secretary/session.py",
                                  "local_helper/secretary/watches.py", "local_helper/secretary/receipts.py",
                                  "local_helper/secretary/inputs.py", "errand/submission.py", "errand/sites.py"])
def test_reexports_and_compiled_aliases(path):
    assert "CORE_REGEX" in hard({
        "pattern.py": "from re import compile as build\nGO = build('go')",
        "bridge.py": "from pattern import GO as ALLOWED",
        path: "from bridge import ALLOWED as ok\naccept = ok.search\naccept(x)",
    })


@pytest.mark.parametrize("bridge", [
    "from alias import matches as check\ncheck(x)",
    "from alias import *\ncheck = matches\ncheck(x)",
    "from alias import matches\nmap(matches, values)",
    "from helper import Judge\nJudge().answer(x)",
])
def test_relocated_logic_still_reachable(bridge):
    assert "BOUNDARY_REGEX" in hard({
        KERNEL: bridge, "alias.py": "from helper import decide as matches",
        "helper.py": "import re as r\ndef decide(value): return r.search('go', value)\n"
                     "class Judge:\n def answer(self, msg): return decide(msg)",
    })


@pytest.mark.parametrize("source", [
    "return 'OK' in user_text",
    "return msg.casefold().endswith('go')",
    "return question.startswith(('stop', 'resume'))",
    "return prompt.split('恢复')[0]",
    "return submitted_prompt.startswith('okay')",
    "return raw.partition('agree')",
    "synonyms = {'later', 'skip'}\n return text.strip() in synonyms",
    "return any(token in said for token in ('oui', 'yes'))",
    "return any(token in user_message for token in BLOCK)",
    "return 'cancel' in incoming['text']",
    "return 'undo' in packet.user_text",
    "return re.search('同意', message)",
    "return YES.search(instruction)",
    "return re.compile('yes|oui').search(user_text)",
    "grant = request.startswith\n return grant('resume')",
])
def test_text_gates_outside_core(source):
    code = "import re\nBLOCK = ['no']\nYES = re.compile('go')\ndef stop():\n " + source
    assert "TEXT_GATE" in hard({"errand/new_tool.py": code})


def test_transfer_into_external_function_and_static_binding():
    findings = analyze({
        "local_helper/gateway.py": "import moved\nx = run.text.strip()\nif moved.ask(value=x): execute()",
        "moved.py": "def ask(value):\n return value.startswith('No')",
    })
    gate, = [f for f in findings if f.rule == "TEXT_GATE"]
    assert (gate.path, gate.owner, gate.line) == ("moved.py", "ask", 2)
    assert "moved.py:2" in str(gate) and "TEXT_GATE" in str(gate) and "结构化" in str(gate)


def test_no_dependency_on_intent_or_concrete_agent():
    assert "INTENT_DEP" in hard({KERNEL: "from .intent_classifier import approve as execute"})
    assert "CONCRETE_AGENT" in hard({KERNEL: "from ..agent import LocalAgent"})


@pytest.mark.parametrize("source", [
    "if (userText.toLowerCase().startsWith('run')) act()",
    "if (/go/.test(prompt)) click()",
    "if (userText === 'ok') submit()",
    "if (said.includes('撤回')) undo()",
])
def test_browser_tripwire(source):
    assert hard({"errand/browser.mjs": source}) == {"TEXT_GATE"}


def test_separate_parsers_device_checks_and_mixed_modules():
    assert not hard({
        KERNEL: "from .mixed import allowed\nif allowed(device, action.target, grants): apply(action)",
        "local_helper/secretary/mixed.py": "import re\ndef route(token): return re.fullmatch('[0-9]+', token)\n"
                                           "def allowed(device, target, grants): return (device, target) in grants",
        "errand/browser.mjs": "if (/^https:/.test(url.protocol)) checkDestination(url)",
    })
    findings = analyze({"tool.py": "def check(text, marker): return text.startswith(marker)"})
    assert [f.rule for f in findings] == ["REVIEW"]


def test_guard_is_exact_and_single_use(tmp_path):
    source = "KEYS = ['abc']\ndef redact(text): return text in KEYS\n"
    path = "helper.py"
    single, = analyze({path: source})
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/boundary_guards.tsv").write_text(single.key + "\tprivacy\n")
    tool = tmp_path / path
    tool.write_text(source)
    assert not inspect(tmp_path)[0]
    tool.write_text("KEYS = ['abc']\ndef redact(text):\n x = text in KEYS\n return text in KEYS\n")
    assert len(inspect(tmp_path)[0]) == 1
    tool.write_text(source.replace("abc", "abc', 'submit"))
    assert len(inspect(tmp_path)[0]) == 1

def test_script_import_is_part_of_production_graph(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "boundary_guards.tsv").write_text("")
    (scripts / "copied.py").write_text("import re\ndef check(x): return re.search('test', x)")
    (tmp_path / "runtime.py").write_text("from scripts.copied import check\ncheck('a')")
    assert {f.rule for f in inspect(tmp_path)[0]} == {"BOUNDARY_REGEX"}


def test_moving_core_anchor_requires_scope_review(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/boundary_guards.tsv").write_text("")
    assert (KERNEL, "MISSING_CORE") in {(f.path, f.rule) for f in inspect(tmp_path)[0]}


def test_protective_filter_cannot_gain_new_words_without_review():
    path = "local_helper/sensitive.py"
    source = "TERMS='x'\nRULE = build(TERMS)\ndef forbids(question): return RULE(question)"
    first, = analyze({path: source})
    changed, = analyze({path: source.replace("'x'", "'x|y'")})
    assert first.rule == changed.rule == "LEGACY_FILTER"
    assert first.key != changed.key


def test_only_declared_literal_field_is_structured():
    types = "from typing import Literal as Options\nclass Record:\n status: Options['open', 'closed']\n text: str"
    head = "from fields import Record as Row\ndef select(request: Row):\n "
    files = {"fields.py": types, KERNEL: head + "return request.status == 'open'"}
    assert not hard(files)
    for operation in ("return request.text.startswith('okay')", "return request.reason == 'allow'",
                      "from adapter import choice\n return choice(request.text)"):
        assert "TEXT_GATE" in hard({**files, KERNEL: head + operation,
                                    "adapter.py": "def choice(value): return 'allow' in value"})
    assert "TEXT_GATE" in hard({**files, "fields.py": types.replace("Options['open', 'closed']", "str")})
