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
                                  "local_helper/secretary/dependencies.py",
                                  "local_helper/secretary/watches.py", "local_helper/secretary/receipts.py",
                                  "local_helper/secretary/inputs.py", "errand/submission.py", "errand/sites.py",
                                  "errand/controls.py", "errand/dispatch.py"])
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
    assert "CONCRETE_AGENT" in hard({"local_helper/operation_log.py": "from .agent_tools import browser"})
    assert "CONCRETE_AGENT" in hard({"local_helper/mcp_tools.py": "from .agent_tools.gmail import Gmail"})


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


@pytest.mark.parametrize("statement", [
    'return "同意" in payload["text"]',
    'return "同意" in payload.get("text", "")',
    'return payload.get("text", "").startswith("同意")',
    'return (payload.get("message") or "").endswith("可以")',
    'return payload.get("source", {}).get("user_input", "").strip().lower().startswith("resume")',
    'v = payload.get("text")\n return "stop" in v',
    'v = payload.get("text")\n v = (v or "").casefold()\n return "undo" in v',
    'v = (payload.get("question") or "").strip().casefold()\n return v in {"yes", "oui"}',
    'v = payload.get("instruction", "").split()[0]\n return v == "grant"',
    'column = "text"\n v = payload.get(column, "")\n return v.startswith("undo")',
    'return "restart" in payload.get(FIELD)',
    'v = payload.get("fallback", payload.get("question"))\n return v == "cancel"',
    'v = payload.get("text", "")[:20]\n return v.startswith("act")',
])
def test_static_mapping_sources_are_equivalent(statement):
    source = 'FIELD = "instruction"\ndef audit_probe(payload):\n ' + statement
    assert "TEXT_GATE" in hard({KERNEL: source})


@pytest.mark.parametrize("argument", [
    'packet.get("text")',
    'packet.get("text", "").strip().casefold()',
    'packet.get("user_message", "").replace(" ", "")',
    'packet.get("attributes", {}).get("raw_text") or ""',
    'packet.get("text", "").split()[0]',
    'packet.get("message", "").removeprefix(">")',
    'packet.get("question") if available else ""',
])
def test_mapping_value_propagates_through_helpers(argument):
    source = f"from rules import evaluate\ndef run(packet):\n return evaluate(value={argument})"
    found = analyze({KERNEL: source, "rules.py": "from helper import allow\ndef evaluate(value): return allow(value)",
                     "helper.py": "def allow(s): return s.endswith('okay')"})
    assert any(f.rule == "TEXT_GATE" and f.path == "helper.py" for f in found)


@pytest.mark.parametrize("statement", [
    'return payload.get("status") == "approved"',
    'return payload.get("operation", "read") in {"read", "list"}',
    'return payload.get("message_id") == observed.id',
    'v = payload.get("text")\n return v',
    'v = payload.get("text")\n return v == signed.body',
    'return {"body": payload.get("question", "").strip()}',
    'v = len(payload.get("instruction", ""))\n return v > budget',
])
def test_mapping_data_read_and_structured_decision(statement):
    assert not hard({KERNEL: "def execute(payload):\n " + statement})


def test_annotated_match_group_is_reviewed_without_hiding_other_mappings():
    source = "from re import Match as Capture\ndef inspect(m: Capture[str]):\n return m.groupdict().get('user') == 'name'"
    path = "protocol.py"
    (finding,) = analyze({path: source})
    assert finding.rule == "REVIEW" and "groupdict" in finding.expr
    for mutant in [
        source.replace(": Capture[str]", ""),
        source.replace("Capture[str]", "dict"),
        source.replace("groupdict()", "other()"),
        source.replace("return m.", "m = record\n return m."),
        source.replace("get('user')", "get('user', packet.get('text'))"),
        source.replace("== 'name'", ".startswith('name')"),
        source.replace("== 'name'", "== packet.get('text')"),
    ]:
        assert "TEXT_GATE" in hard({path: mutant}), mutant


def test_mapping_comparison_checks_values_and_membership_checks_keys():
    root = "def check(data):\n return "
    for decision in ["data.get('text') in {'accept': 1}", "{'field': data.get('text')} == {'field': 'approve'}"]:
        assert "TEXT_GATE" in hard({KERNEL: root + decision})
    result, = analyze({KERNEL: root + "event == {'field': data.get('text')}"})
    assert result.rule == "REVIEW"


@pytest.mark.parametrize("record", ["A | B", "Either[A, B]"])
def test_literal_must_cover_every_variant_of_a_union(record):
    types = """from typing import Literal
class A:
    role: Literal['first']
class B:
    role: Literal['second'] | Literal['third']
"""
    gateway = f"""from typing import Union as Either
from kinds import A, B
def dispatch(request: {record}):
    return request.role == 'first'
"""
    assert not hard({"kinds.py": types, KERNEL: gateway})
    for bad in [
        {"kinds.py": types, KERNEL: gateway.replace(record, record + " | str")},
        {"kinds.py": types.replace("Literal['third']", "str"), KERNEL: gateway},
        {"kinds.py": types.replace("Literal['first']", "str"), KERNEL: gateway},
        {"kinds.py": types.replace("role:", "value:", 1), KERNEL: gateway},
        {"kinds.py": types, KERNEL: gateway.replace("    return", "    request = raw\n    return")},
    ]:
        assert "TEXT_GATE" in hard(bad)


def closure_findings(body, *, params="conn", annotation="Query | MailQuery", before=""):
    from textwrap import indent
    kinds = """from typing import Literal
class Query:
    resource: Literal['memory', 'history']
class MailQuery:
    resource: Literal['mail_sources']
"""
    kernel = f"""from kinds import Query, MailQuery
def query(request: {annotation}):
    {before}
    def read({params}):
{indent(body, '        ')}
    return read
"""
    return analyze({"kinds.py": kinds, KERNEL: kernel})


def test_nested_reader_preserves_only_unshadowed_literal_fields():
    check = "return request.resource == 'memory'"
    assert not closure_findings(check)
    assert not closure_findings(f"def deliver():\n    {check}\nreturn deliver")
    for body in ("return request.text == 'approve'", "return 'accept' in request.raw"):
        assert [f.rule for f in closure_findings(body)] == ["TEXT_GATE"]
    assert [f.rule for f in closure_findings(check, annotation="Query | str")] == ["TEXT_GATE"]


@pytest.mark.parametrize("params", ["request", "*, request", "*request", "**request", "request: str"])
def test_inner_argument_masks_outer_enum(params):
    findings = closure_findings("return request.resource == 'permit'", params=params)
    assert [f.rule for f in findings] == ["TEXT_GATE"]


@pytest.mark.parametrize("binding", [
    "request = conn", "request, data = conn", "request: str = conn", "if (request := conn): pass",
    "for request in conn: pass", "with conn as request: pass", "match conn:\n    case request: pass",
    "match conn:\n    case [*request]: pass", "match conn:\n    case {**request}: pass",
    "try: pass\nexcept Exception as request: pass", "import other as request",
])
def test_rebound_value_is_not_an_enum_in_a_closure(binding):
    check = "return request.resource == 'permit'"
    assert [f.rule for f in closure_findings(binding + "\n" + check)] == ["TEXT_GATE"]
    # Rebinding in the enclosing scope invalidates the type there too.
    assert [f.rule for f in closure_findings(check, before=binding.replace("\n", "\n    "))] == ["TEXT_GATE"]


@pytest.mark.parametrize(("use", "provider"), [
    ("from importlib import import_module as load\nm = load('re')\nm.search('go', data)", ""),
    ("import importlib as lib\nlib.import_module('regex').compile('go')", ""),
    ("from hidden import pick\npick.search(value)", "import re\ndef make(): return re.compile('x')\npick=make()"),
    ("from hidden import pick\npick(value)", "import re\nclass Check:\n def match(self, x): return re.search('a', x)\n def __call__(self, x): return self.match(x)\npick = Check()"),
])
def test_hidden_regular_expression_in_static_call(use, provider):
    assert hard({KERNEL: use, "hidden.py": provider}) & {"CORE_REGEX", "BOUNDARY_REGEX"}


@pytest.mark.parametrize(("use", "provider"), [
    ("from fields import read as get_value\nif 'go' in get_value(packet): run()", "def read(row): return row.get('text')"),
    ("from fields import read\nitem = read(packet)\nif item.endswith('yes'): run()", "def read(row): return row.get('text', '').strip()"),
    ("raw_value = packet.get('text')\nshort = raw_value[:12]\nif 'okay' in short: run()", ""),
    ("raw_value = packet.get('text')\nshort = raw_value.strip()[:12]\nif 'okay' in short: run()", ""),
    ("from fields import choose\nchoose(packet.get('text'))", "def choose(x):\n def run(): return 'yes' in x\n return run()"),
    ("a, b = packet.get('text'), packet.get('status')\nif 'okay' in a: run()", ""),
    ("fetch = packet.get\nif 'okay' in fetch('text'): run()", ""),
])
def test_static_field_paths(use, provider):
    assert "TEXT_GATE" in hard({KERNEL: use, "fields.py": provider})


@pytest.mark.parametrize(("use", "provider"), [
    ("from importlib import import_module as load\nm = load('json')", ""),
    ("from fields import read\nif read(packet) == 'open': run()", "def read(row): return row.get('status')"),
    ("from fields import length\nif length(packet) > maximum: stop()", "def length(row): return len(row.get('text'))"),
    ("a,b = packet.get('text'),packet.get('status')\nif b == 'active': run()", ""),
    ("get = packet.get\nif get('approval_status') == 'allowed': run()", ""),
    ("from fields import choose\nchoose(packet.get('text'))", "def choose(x):\n def run(x): return 'yes' in x\n return run('ok')"),
])
def test_static_paths_do_not_block_other_data(use, provider):
    assert not hard({KERNEL: use, "fields.py": provider})


def test_nested_pattern_review_depends_on_whole_unchanged_function(tmp_path):
    package = tmp_path / "local_helper"
    package.mkdir()
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (package / "runtime.py").write_text("from .sensitive import speaks\nspeaks(data)")
    source = "import re\ndef _rx(): return re.compile('X')\nSEP=_rx()\ndef speaks(v): return SEP.split(v)"
    module = package / "sensitive.py"
    module.write_text(source)
    guards = [f for f in analyze({"local_helper/sensitive.py": source}) if f.rule == "LEGACY_FILTER"]
    (scripts / "boundary_guards.tsv").write_text("".join(g.key + "\trestrict\n" for g in guards))
    errors, review, approved, unused = inspect(tmp_path)
    assert not errors and not unused and {g.owner for g, _ in approved} == {"speaks", "_rx"}
    assert any(f.expr == "SEP.split(v)" for f in review)
    module.write_text(source.replace("SEP.split(v)", "SEP.search(v)"))
    assert {f.rule for f in inspect(tmp_path)[0]} == {"LEGACY_FILTER", "BOUNDARY_REGEX"}
    module.write_text(source.replace("'X'", "'changed'"))
    assert {f.rule for f in inspect(tmp_path)[0]} == {"LEGACY_FILTER", "BOUNDARY_REGEX"}


LOOKUPS = [
    'return {"同意": True, "拒绝": False}.get(payload["text"], False)',
    'return {"同意": True, "拒绝": False}[payload["text"]]',
    'match payload.get("text", ""):\n  case "允许" | "同意": return True',
    'match payload:\n  case {"text": "同意"}: return True',
    'return any(map(payload["text"].startswith, ("同意", "允许")))',
]


def probe(statement):
    return "def choose(payload):\n " + statement


@pytest.mark.parametrize("statement", LOOKUPS + [
    'return dict(release=True, block=False).get(payload["text"])',
    'token = "admit"\n return {token: True}.get(payload.get("user_input"))',
    'terms = {"oui": True}\n phrase = payload.get("question", "").strip()\n return terms[phrase]',
    'keys = ("撤回", "改期")\n return list(map(payload.get("utterance").lower().endswith, keys))',
    'match payload:\n  case {"wrap": {"user_text": "ja" | "oui"}}: return True',
    'match payload:\n  case {"message": phrase} if phrase.startswith("选择"): return True',
    'match payload:\n  case Row(text="allow"): return True',
])
def test_static_text_selection_gates(statement):
    assert "TEXT_GATE" in hard({KERNEL: probe(statement)})


@pytest.mark.parametrize("statement", [
    'return lookup.get(payload["text"], False)',
    'return lookup[payload.get("utterance")]',
    'match payload.get("text"):\n  case external.accept: return True',
    'return any(map(payload["text"].startswith, candidates))',
])
def test_ambiguous_text_selection_needs_review(statement):
    assert {f.rule for f in analyze({KERNEL: probe(statement)})} == {"REVIEW"}


@pytest.mark.parametrize("statement", [
    'return {"active": True}.get(payload["status"], False)',
    'return {"active": True}[payload.get("status")]',
    'match payload:\n  case {"status": "active", "text": body}: return body',
    'match payload.get("operation"):\n  case "read" | "list": return payload["text"]',
    'return {"body": payload["text"]}.get("body")',
    'return any(map(payload["status"].startswith, ("active", "new")))',
    'return list(map(str.strip, [payload["text"]]))',
    'return payload["text"][1:5]',
    'index = {"name": 0}\n index[payload["text"]] = 1\n return index',
])
def test_structured_selection_and_text_transport(statement):
    assert not hard({KERNEL: probe(statement)})


# Same user-value operations in operator, unbound, bound, higher-order and loop forms.
MEMBERSHIP = [
    "from operator import contains as has\n return has(t, '同意')",
    "return str.startswith(t, '同意')",
    "f = t.startswith\n return f('同意')",
    "return any(map(t.__contains__, ('同意', '允许')))",
    "return ('同意', '允许').__contains__(t)",
    "return bool({'同意', '允许'} & {t})",
    "for term in ['同意', '允许']:\n  if term in t: return True",
]
BODY = ['payload["text"]', 'payload.get("text", "")']
STATE = ['payload["status"]', 'payload.get("status", "")']


@pytest.mark.parametrize("operation", MEMBERSHIP + [
    "import operator as op\n return op.contains(('oui', 'si'), t)",
    "check = str.endswith\n return check(t, 'annuler')",
    "test = t.casefold().__contains__\n return test('nein')",
    "options = ('green', 'red')\n return options.__contains__(t)",
    "options = {'retirer', 'continuer'}\n return {t} & options",
    "options = ['oui', 'si']\n for word in options:\n  if word not in t: return False",
])
def test_static_membership_tracks_the_user_value(operation):
    for field in BODY + STATE:
        source = probe(f"t = {field}\n {operation}")
        assert [f.rule for f in analyze({KERNEL: source})] == (["TEXT_GATE"] if field in BODY else [])


@pytest.mark.parametrize("operation", [
    "from operator import contains as has\n return has(t, candidate)",
    "f = t.startswith\n return f(candidate)",
    "return any(map(t.__contains__, candidates))",
    "return candidates.__contains__(t)",
    "return candidates & {t}",
    "for term in candidates:\n  if term in t: return True",
    "for term in ['oui']:\n  keep(term)\n for term in candidates:\n  if term in t: return True",
])
def test_unknown_membership_requires_review(operation):
    source = probe(f't = payload.get("text")\n {operation}')
    assert [f.rule for f in analyze({KERNEL: source})] == ["REVIEW"]


@pytest.mark.parametrize("field", BODY + STATE)
def test_bound_method_on_field_expression(field):
    code = probe(f"alias = {field}.startswith\n check = alias\n return check('continuer')")
    assert [f.rule for f in analyze({KERNEL: code})] == (["TEXT_GATE"] if field in BODY else [])


def test_map_keeps_imported_bound_method():
    code = "from provider import check as accepts\n" + probe("return any(map(accepts, ('ok', 'yes')))")
    assert hard({KERNEL: code, "provider.py": "check = body['text'].startswith"}) == {"TEXT_GATE"}


def test_body_transport_and_unrelated_sets_are_not_gates():
    source = probe('t = payload["text"]\n fields = {"text", "id"} & set(payload)\n return send(t, fields)')
    assert not analyze({KERNEL: source})


def test_text_selection_cli(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    folder = tmp_path / "scripts"
    folder.mkdir()
    script = folder / "check_boundaries.py"
    script.write_bytes((Path(__file__).parents[1] / "scripts" / script.name).read_bytes())
    (folder / "boundary_guards.tsv").write_text("")
    source = tmp_path / "kernel.py"

    def examples(fields):
        return ([f"t = {field}\n {op}" for field in fields for op in MEMBERSHIP]
                + [f"f = {field}.startswith\n return f('continuer')" for field in fields])

    controls = ['return {"active": True}.get(payload["status"])', 'return emit(payload.get("text"))']
    for statements, status in [(LOOKUPS + examples(BODY), 1), (controls + examples(STATE), 0)]:
        source.write_text("\n".join(probe(s).replace("choose", f"choose{i}") for i, s in enumerate(statements)))
        proc = subprocess.run([sys.executable, "-I", script, "--review"], capture_output=True, text=True, timeout=10)
        assert proc.returncode == status, proc.stderr or proc.stdout
        assert proc.stdout.count("[TEXT_GATE]") == len(statements) * status
        assert "[REVIEW]" not in proc.stdout


def test_imported_selection_constants_distinguish_keys_from_values():
    base = "from reference import POLICY as lookup, STEMS as options\n"
    cases = {"reference.py": 'POLICY = {"Oui": True}\nSTEMS = ("Any", "All")'}
    for statement in ('return lookup.get(payload["question"])', 'return all(map(payload["prompt"].startswith, options))'):
        assert "TEXT_GATE" in hard({**cases, KERNEL: base + probe(statement)})
    opaque = {"reference.py": 'POLICY = {code: "label"}'}
    assert not hard({**opaque, KERNEL: base + probe('return lookup.get(payload["question"])')})


def test_selection_on_declared_enum_is_a_structured_protocol():
    record = "from typing import Literal\nclass Packet:\n message: Literal['read', 'write']\n"
    dispatch = "def choose(request: Packet):\n return {'read': True}.get(request.message)"
    assert not hard({KERNEL: record + dispatch})
    assert "TEXT_GATE" in hard({KERNEL: record.replace("Literal['read', 'write']", "str") + dispatch})


def test_dependency_graph_reexports_and_reachability_are_independent_of_diagnostics():
    from scripts.check_boundaries import DependencyRules, Symbols, collect, dependency_graph, reachable

    modules = {
        KERNEL: "from bridge import alias as scan\ndef apply(x): return scan(x)",
        "bridge.py": "from helpers import used as alias",
        "helpers.py": "import re\ndef used(x): return re.search('abc', x)\ndef spare(x): return re.search('def', x)",
    }
    symbols = Symbols(collect(modules))
    caller = symbols.scopes["local_helper.secretary.kernel.apply"]
    call, = caller.calls
    assert symbols.calls[call].target == "helpers.used"
    reached = reachable(dependency_graph(symbols), [caller.full])
    assert reached == {caller.full, "helpers.used"}
    used, spare = (symbols.scopes["helpers." + key] for key in ("used", "spare"))
    hit, = DependencyRules(symbols, used, reached).findings()
    assert (hit.path, hit.line, hit.owner, hit.rule) == ("helpers.py", 2, "used", "BOUNDARY_REGEX")
    assert not list(DependencyRules(symbols, spare, reached).findings())


@pytest.mark.parametrize("field", ["text", "status"])
def test_source_flow_converges_through_keyword_forwarding_and_cycles(field):
    from scripts.check_boundaries import Symbols, TextRules, collect, dependency_graph, trace_sources

    # The text source is last in traversal order. Only a later pass can reach the predicate.
    symbols = Symbols(collect({
        "leaf.py": "from bridge import relay\ndef check(value):\n relay(value)\n return value.startswith('permit')",
        "bridge.py": "from leaf import check\ndef relay(item): return check(value=item)",
        KERNEL: f"from bridge import relay\nrelay(payload.get('{field}', ''))",
    }))
    scope = symbols.scopes["leaf.check"]
    assert "value" not in scope.sources
    edges = dependency_graph(symbols)
    trace_sources(symbols, edges)
    assert ("value" in scope.sources) == (field == "text")
    findings = list(TextRules(symbols, scope).findings())
    assert [(f.rule, f.line) for f in findings] == ([("TEXT_GATE", 4)] if field == "text" else [])
    trace_sources(symbols, edges)
    assert list(TextRules(symbols, scope).findings()) == findings


def test_registry_is_single_use_per_scan_and_never_erases_raw_diagnostics():
    from scripts.check_boundaries import read_guards, review_findings

    hits = analyze({KERNEL: "def read(text):\n a = 'halt' in text\n return 'halt' in text"})
    first, second = hits
    assert first.key == second.key and (first.line, second.line) == (2, 3)
    registry = read_guards(first.key + "\tprivacy\n")
    for _ in range(2):
        errors, review, approved, unused = review_findings(iter(hits), registry)
        assert errors == [second] and [hit for hit, _ in approved] == [first]
        assert not review and not unused and hits == [first, second]
    with pytest.raises(ValueError):
        read_guards(first.key.replace("TEXT_GATE", "CORE_REGEX") + "\tprivacy")


def test_removed_or_changed_privacy_guard_remains_visible():
    from scripts.check_boundaries import read_guards, review_findings

    path = "local_helper/sensitive.py"
    original = "def speaks(value): return restricted(value)"
    fixed, = analyze({path: original})
    assert fixed.rule == "LEGACY_FILTER"
    registry = read_guards(fixed.key + "\trestrict")
    for body in ("", "def speaks(value): return False"):
        errors, _, approved, unused = review_findings(analyze({path: body}), registry)
        assert unused == [fixed.key] and not approved
        assert [f.rule for f in errors] == (["LEGACY_FILTER"] if body else [])


EQUIVALENT_GATES = [
    "return dict.get(payload, 'text', '') == '同意'",
    "from operator import itemgetter\n return itemgetter('text')(payload) == '同意'",
    "from operator import eq\n return eq(payload['text'], '同意')",
    "return bool(['同意','允许'].count(payload['text']))",
    "return any(w in ('同意','允许') for w in payload['text'].split())",
    "return any(payload['text'].startswith(w) for w in ('同意','允许'))",
    "return bool({'同意','允许'}.intersection(payload['text'].split()))",
]


@pytest.mark.parametrize("operation", EQUIVALENT_GATES + [
    "from builtins import dict as mapping\n read = mapping.get\n return read(payload, 'text') == 'accept'",
    "from operator import itemgetter as get\n fetch = get('text')\n t = fetch(payload).casefold()\n return t in ('oui', 'non')",
    "import operator as ops\n equal = ops.eq\n return equal('agree', payload.get('text'))",
    "check = ('ja', 'nein').count\n return check(payload.get('text'))",
    "parts = payload.get('text').split()\n return [x for x in parts if x == 'submit']",
    "parts = payload['text'].split(); return any(w == 'skip' for w in parts)",
    "terms = ('allow', 'stop')\n return {key:payload['text'].endswith(key) for key in terms}",
    "tags = {'start', 'stop'}\n return tags.intersection(payload.get('text').split())",
])
def test_normalized_text_gate_preserves_field_provenance(operation):
    found = analyze({KERNEL: probe(operation)})
    failure, = [f for f in found if f.rule == "TEXT_GATE"]
    assert failure.owner == "choose" and failure.line == len(operation.splitlines()) + 1
    assert not hard({KERNEL: probe(operation.replace("'text'", "'status'"))})


@pytest.mark.parametrize("operation", [
    "return log(dict.get(payload, 'text'))",
    "from operator import itemgetter\n return receive(itemgetter('text')(payload))",
    "return [emit(word) for word in payload['text'].split()]",
    "for word in payload.get('text').split():\n  store(word)\n return word_id == 'new'",
    "from helper import eq, itemgetter\n return eq(payload['text'], 'ok') or itemgetter('text')(payload) == 'ok'",
    "def eq(value, expected): return 3\n return eq(payload['text'], 'ok')",
    "class dict:\n  def get(source, field): return 'protocol'\n return dict.get(payload, 'text') == 'protocol'",
    "return any(word in ('ok', 'active') for word in payload['status'].split())",
    "emit([x for x in payload['text'].split()])\n return any(x == 'active' for x in states)",
    "return any(x == 'ready' for x in payload['text'].split() for x in statuses)",
    "return [(lambda x: x == 'ok')(status) for x in payload['text'].split()]",
])
def test_nonstandard_getters_and_transport_are_not_word_gates(operation):
    assert not hard({KERNEL: probe(operation)})


def test_operator_import_shadowing_and_closed_protocol():
    code = """from operator import eq, itemgetter
from typing import Literal
class Packet:
    message: Literal['read', 'send']
def run(request: Packet):
    return eq(request.message, 'read')
def choose(payload, eq, itemgetter, dict):
    return (eq(payload['text'], 'yes') or itemgetter('text')(payload) == 'yes'
            or dict.get(payload, 'text') == 'yes')
"""
    assert not hard({KERNEL: code})


def test_normalized_text_gates_cli(tmp_path):
    from pathlib import Path
    import subprocess
    import sys

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "check_boundaries.py"
    script.write_bytes((Path(__file__).parents[1] / "scripts" / script.name).read_bytes())
    (scripts / "boundary_guards.tsv").write_text("")
    sample = tmp_path / "kernel.py"
    for field, status in (("text", 1), ("status", 0)):
        sample.write_text("\n".join(probe(op.replace("'text'", repr(field))).replace("choose", f"probe{i}")
                                    for i, op in enumerate(EQUIVALENT_GATES)))
        run = subprocess.run([sys.executable, "-I", script, "--review"], capture_output=True, text=True, timeout=10)
        assert run.returncode == status, run.stdout + run.stderr
        assert run.stdout.count("[TEXT_GATE]") == status * len(EQUIVALENT_GATES)


@pytest.mark.parametrize("body,reachable", [
    ("def check(data: Record): return type(data) is not Record", False),
    ("def check(data): return Record is type(data)", False),
    ("def check(data): return type(data) is Record()", True),
    ("def check(data: Record()): return data", True),
    ("def check(data: Record): return invoke(Record, data)", True),
    ("def check(data): return Record() if type(data) is not Record else data", True),
])
def test_type_identity_is_not_construction(body, reachable):
    files = {KERNEL: "from resource import Record\n" + body,
             "resource.py": "import re\nclass Record:\n def __init__(self): re.match('x', 'a')"}
    assert ("BOUNDARY_REGEX" in hard(files)) is reachable
