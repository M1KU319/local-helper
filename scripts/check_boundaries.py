"""Offline architecture lint. Parse source only, never import application modules."""
from __future__ import annotations

import argparse
import ast
import re
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
ANCHORS = ("local_helper/secretary/kernel.py", "local_helper/secretary/authority.py", "local_helper/runtime.py")
CORE = {"kernel", "authority", "runtime", "contracts", "executor", "permissions", "submission"}
SECRETARY_CORE = {"batches", "catalog", "dependencies", "inputs", "receipts", "reminders", "session", "watches"}
REGEX = {"re", "regex", "re2", "google_re2", "_sre", "sre_compile"}
INTENT = {"intent", "intents", "intent_classifier", "intent_detector", "semantic_gate", "user_intent",
          "infer_intent", "classify_intent", "detect_intent", "intent_judge"}
TEXT = {"said", "message", "prompt", "instruction", "utterance", "question", "raw", "text", "query",
        "typed", "user_text", "request_text", "user_input", "user_message", "instructions", "prose",
        "userText", "msg", "utter", "user_prompt", "words", "user_said", "raw_text", "sentence",
        "line", "user", "request", "original", "input_text", "utterance_text", "submitted_prompt"}
PREDICATES = {"startswith", "endswith", "__contains__"}
UNBOUND_PREDICATES = {"operator.contains"} | {f"str.{method}" for method in PREDICATES}
STRING_OPS = PREDICATES | {"find", "rfind", "split", "rsplit", "partition", "rpartition", "removeprefix",
                           "removesuffix", "index", "count", "replace"}
TEXT_TRANSFORMS = {"strip", "rstrip", "lstrip", "lower", "upper", "casefold", "title", "capitalize", "swapcase",
                   "normalize", "flat", "split", "rsplit", "partition", "rpartition", "join", "replace",
                   "removeprefix", "removesuffix"}
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
MESSAGES = {
    "MISSING_CORE": ("核心区入口已移除或改名", "审查新入口和依赖图，更新锚点"),
    "LEGACY_FILTER": ("保守隐私过滤器发生变化", "核对正反例和实际外发，不能以文字签发授权"),
    "BOUNDARY_REGEX": ("核心区调用链到达未登记的模式", "核实为独立协议、校验或隐私函数并添加有行为证据的精确登记"),
    "CONCRETE_AGENT": ("内核依赖具体 Agent", "在组合入口注入实现，只依赖契约"),
    "CORE_REGEX": ("核心区依赖正则或预编译模式", "格式校验放在协议入口，语义选择归 Agent"),
    "INTENT_DEP": ("依赖文本意图判断器", "移除判断器，读取结构化决定或可信授权状态"),
    "TEXT_GATE": ("执行路径按自由文本内容分支", "改用结构化字段，核对来源和权限"),
    "REVIEW": ("文本或动态调用需要人工核查", "追到实际读写、授权或回执，审查是否改变决定"),
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    owner: str
    rule: str
    expr: str
    binding: str = ""
    factory: tuple[str, str] | None = None

    @property
    def key(self):
        return f"{self.path} {self.owner} {self.rule} {sha256((self.expr+self.binding).encode()).hexdigest()[:16]}"

    def __str__(self):
        why, fix = MESSAGES[self.rule]
        return f"{self.path}:{self.line} [{self.rule}] {self.owner} {why}。{fix}。{self.expr[:120]}"


def module(path):
    return ".".join(Path(path).with_suffix("").parts).removesuffix(".__init__")


def nodes(tree):
    """Separate module, class and nested callable scopes."""
    for child in ast.iter_child_nodes(tree):
        yield child
        if not isinstance(child, DEFS):
            yield from nodes(child)


def name(n):
    if isinstance(n, ast.Name):
        return n.id
    if isinstance(n, ast.Attribute):
        root = name(n.value)
        return root + "." + n.attr if root else ""
    if isinstance(n, ast.Call):
        target = name(n.func)
        if target in {"__import__", "importlib.import_module", "import_module"} and n.args:
            return literal(n.args[0])
        if target == "getattr" and len(n.args) >= 2:
            return name(n.args[0]) + "." + literal(n.args[1])
        return target
    return ""


def literal(n):
    return n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else ""


def field_key(n):
    if isinstance(n, ast.Subscript):
        return n.slice
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get" and n.args:
        return n.args[0]


def key(n):
    if (field := field_key(n)) is not None:
        return literal(field)
    return name(n).rsplit(".", 1)[-1]


def literals(pattern):
    """Unescaped words or alternatives, as opposed to an opaque parser/identifier expression."""
    return all(word and all(c.isalpha() or c == " " for c in word) for word in literal(pattern).split("|"))


def words(node):
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return any(words(x) for x in node.elts)
    if isinstance(node, ast.Dict):
        return any(words(x) for x in node.keys)
    return any(c.isalpha() for c in literal(node))


def text_patterns(pattern, free):
    """Inspect the selected field, never unrelated literals in a sibling pattern."""
    if isinstance(pattern, ast.MatchMapping):
        for field, sub in zip(pattern.keys, pattern.patterns):
            yield from text_patterns(sub, literal(field) in TEXT)
    elif isinstance(pattern, ast.MatchClass):
        for attr, sub in zip(pattern.kwd_attrs, pattern.kwd_patterns):
            yield from text_patterns(sub, attr in TEXT)
    else:
        if free and isinstance(pattern, (ast.MatchValue, ast.MatchAs)):
            yield pattern
        for sub in ast.iter_child_nodes(pattern):
            if isinstance(sub, ast.pattern):
                yield from text_patterns(sub, free)


class Scope:
    def __init__(self, path, full, tree):
        self.path, self.full, self.mod = path, full, module(path)
        self.tree = tree
        self.owner = full.removeprefix(self.mod).lstrip(".") or "<module>"
        self.nodes = list(nodes(tree))
        self.parameters = (*tree.args.posonlyargs, *tree.args.args, *tree.args.kwonlyargs) if isinstance(tree, DEFS[:2]) else ()
        self.args = [a.arg for a in self.parameters]
        self.symbols, self.assignments, self.stars = {}, {}, []
        self.bindings = []
        self.sources = set(TEXT)
        self.enums = {}
        self.matches = set()
        self.fields, self.returned = set(), set()
        self.returns = [n.value for n in self.nodes if isinstance(n, ast.Return) and n.value]
        self.calls, self.cases = [], []
        for n in self.nodes:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                prefix = ""
                if isinstance(n, ast.ImportFrom):
                    parts = self.mod.split(".")
                    if n.level:
                        cut = n.level - int(path.endswith("/__init__.py"))
                        prefix = ".".join(parts[:len(parts)-cut]) + "."
                    prefix += (n.module + ".") if n.module else ""
                for item in n.names:
                    dest = prefix + item.name
                    if item.name == "*":
                        self.stars.append(dest[:-2])
                    else:
                        k = item.asname or item.name.split(".")[0]
                        self.symbols[k] = dest if prefix or item.asname else k
            elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and n.value:
                for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                    pairs = [(t, n.value)]
                    if (isinstance(t, (ast.Tuple, ast.List)) and isinstance(n.value, (ast.Tuple, ast.List))
                            and len(t.elts) == len(n.value.elts)):
                        pairs = zip(t.elts, n.value.elts)
                    for var, value in pairs:
                        if isinstance(var, ast.Name):
                            if var is t:
                                self.assignments[var.id] = value
                            self.bindings.append((var.id, value))
            elif isinstance(n, ast.Call):
                self.calls.append(n)
            elif isinstance(n, ast.Match):
                self.cases.extend((n.subject, case.pattern) for case in n.cases)

    def rebindings(self):
        """Names that cannot safely retain a parameter's declared type in this scope."""
        names = set(self.symbols)  # imports and named definitions
        for n in self.nodes:
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                names.add(n.id)  # assignments, loops, comprehensions and context managers
            elif isinstance(n, ast.arg) and n not in self.parameters:
                names.add(n.arg)  # variadics and lambda arguments
            elif isinstance(n, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and n.name:
                names.add(n.name)
            elif isinstance(n, ast.MatchMapping) and n.rest:
                names.add(n.rest)
            elif isinstance(n, (ast.Global, ast.Nonlocal)):
                names.update(n.names)
        return names

    def captured_field(self, node):
        """Only a named group read from an annotated re.Match, with no text fallback."""
        if not (isinstance(node, ast.Call) and literal(field_key(node))
                and len(node.args) == 1 and not node.keywords):
            return False
        groups = node.func.value
        return (isinstance(groups, ast.Call) and not groups.args and not groups.keywords
                and isinstance(groups.func, ast.Attribute) and groups.func.attr == "groupdict"
                and isinstance(groups.func.value, ast.Name) and groups.func.value.id in self.matches)

    def text_field(self, node):
        if node in self.returned or isinstance(node, ast.Name) and node.id in self.fields:
            return True
        field = field_key(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.args:
            getter = self.assignments.get(node.func.id)
            if isinstance(getter, ast.Attribute) and getter.attr == "get":
                field = node.args[0]
        if isinstance(field, ast.Name):
            field = self.assignments.get(field.id, self.top.assignments.get(field.id))
        return literal(field) in TEXT

    def field_value(self, node):
        return self.carries(node) and any(self.text_field(part) for part in ast.walk(node))

    def carries(self, node):
        """Track values through assignment and helper calls, not every use of a string (e.g. len)."""
        if isinstance(node, ast.Attribute) and node.attr in self.enums.get(name(node.value), ()):
            return False
        if self.text_field(node) or isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)) and key(node) in self.sources:
            return True
        if isinstance(node, ast.Call):
            if field_key(node) is not None:
                return any(self.carries(x) for x in node.args[1:])
            if isinstance(node.func, ast.Attribute) and node.func.attr in TEXT_TRANSFORMS:
                if self.carries(node.func.value):
                    return True
            return key(node.func) in {"normalize", "flat", "join"} and self.reads(node)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            return any(self.carries(x) for x in node.values)
        if isinstance(node, ast.IfExp):
            return self.carries(node.body) or self.carries(node.orelse)
        if isinstance(node, ast.Subscript) and isinstance(node.slice, (ast.Slice, ast.Constant)):
            return not literal(node.slice) and any(self.text_field(part) for part in ast.walk(node.value))
        return False

    def reads(self, node):
        # A free-text receiver name does not make every field a natural-language input.
        # Only a field statically declared as typing.Literal is known to be finite.
        if isinstance(node, ast.Attribute) and node.attr in self.enums.get(name(node.value), ()):
            return False
        if self.text_field(node) or isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)) and key(node) in self.sources:
            return True
        return any(self.reads(child) for child in ast.iter_child_nodes(node))

    def find(self, node, rule, binding=""):
        if rule in {"TEXT_GATE", "BOUNDARY_REGEX", "LEGACY_FILTER"}:
            used = set()
            todo = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            while todo:
                k = todo.pop()
                used.add(k)
                declaration = self.assignments.get(k, self.top.assignments.get(k))
                if declaration is not None and k.isupper():
                    todo.update(n.id for n in ast.walk(declaration) if isinstance(n, ast.Name) and n.id not in used)
            # Pin the exact referenced list or compiled pattern, not just its variable name.
            for k in sorted(used):
                declaration = self.assignments.get(k, self.top.assignments.get(k))
                if declaration and (k.isupper() or words(declaration)):
                    binding += ast.unparse(declaration)
        return Finding(self.path, node.lineno, self.owner, rule, ast.unparse(node), binding)


def collect(sources):
    scopes = {}

    def add(path, full, tree):
        scope = scopes[full] = Scope(path, full, tree)
        scope.top = scopes[scope.mod]
        for child in scope.nodes:
            if isinstance(child, DEFS):
                scope.symbols[child.name] = full + "." + child.name
                add(path, full + "." + child.name, child)

    for path, source in sources.items():
        add(path, module(path), ast.parse(source, path))
    return scopes


def analyze(sources):
    """Return findings before exact, reviewed exceptions. Accept in-memory repositories for tests."""
    scopes = collect({p: source for p, source in sources.items() if p.endswith(".py")})
    bindings = {}
    for s in scopes.values():
        parent = scopes.get(s.full.rpartition(".")[0])
        if parent and isinstance(parent.tree, ast.ClassDef) and s.args[:1] == ["self"]:
            bindings[s.full + ".self"] = parent.full
        for alias, dest in s.symbols.items():
            if s.mod.startswith("errand.") and ("errand." + dest.split(".")[0]) in scopes:
                dest = "errand." + dest
            bindings[s.full + "." + alias] = dest
        for alias, val in s.assignments.items():
            if isinstance(val, ast.Call):
                imported = s.symbols.get(name(val.func), "").rsplit(".", 1)[-1]
                if key(val.func) == "partial" and val.args:
                    val = val.args[0]
                elif imported != "compile" and key(val.func) not in {"getattr", "compile", "import_module", "__import__"}:
                    if isinstance(val.func, ast.Name) and val.func.id[:1].isupper():
                        val = val.func
                    else:
                        continue
            if ref := name(val):
                bindings[s.full + "." + alias] = (s.full, ref)

    def resolve(where, symbol, dependencies=None):
        if not symbol:
            return ""
        seen = set()
        while True:
            first, _, rest = symbol.partition(".")
            if where:
                here = where
                while here:
                    candidate = here + "." + first
                    if candidate in bindings or candidate in scopes:
                        symbol = here + "." + symbol
                        break
                    if here in scopes:
                        star = next((m for m in scopes[here].stars
                                     if m in REGEX or m + "." + first in bindings), None)
                        if star:
                            symbol = star + "." + symbol
                            break
                    here = here.rpartition(".")[0]
                where = ""
            prefix = symbol
            while prefix and prefix not in bindings:
                prefix = prefix.rpartition(".")[0]
            if not prefix or prefix in seen:
                break
            seen.add(prefix)
            suffix, dest = symbol[len(prefix):], bindings[prefix]
            if isinstance(dest, tuple):
                where, dest = dest
                if dependencies is not None:
                    definition = scopes[where].assignments[prefix.rsplit(".", 1)[1]]
                    dependencies.append(definition)
            symbol = dest + suffix
        return symbol

    # A module-level alias may acquire its pattern through a local factory.
    factories = {}
    for s in scopes.values():
        for alias, expr in s.assignments.items():
            if not isinstance(expr, ast.Call):
                continue
            target = resolve(s.full, name(expr.func))
            if target in {"importlib.import_module", "__import__"} and expr.args and literal(expr.args[0]):
                bindings[s.full + "." + alias] = literal(expr.args[0])
            elif target in scopes:
                for result in scopes[target].returns:
                    value = resolve(target, name(result))
                    if value.split(".")[0] in REGEX:
                        bindings[s.full + "." + alias] = value
                        factories[s.full + "." + alias] = (scopes[target].path, scopes[target].owner)

    def alternatives(scope, annotation):
        if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
            yield from alternatives(scope, annotation.left)
            yield from alternatives(scope, annotation.right)
        elif (isinstance(annotation, ast.Subscript) and isinstance(annotation.slice, ast.Tuple)
              and resolve(scope.full, name(annotation.value)) == "typing.Union"):
            for member in annotation.slice.elts:
                yield from alternatives(scope, member)
        else:
            yield annotation

    enum_fields = defaultdict(set)
    for s in scopes.values():
        if isinstance(s.tree, ast.ClassDef):
            for field in s.tree.body:
                if (isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
                        and all(isinstance(t, ast.Subscript) and resolve(s.full, name(t.value)) in
                                {"typing.Literal", "typing_extensions.Literal"} for t in alternatives(s, field.annotation))):
                    enum_fields[s.full].add(field.target.id)
    for s in scopes.values():
        # collect() visits enclosing functions first. A closed field type belongs to the
        # lexical binding, independently of whether the name is already a text source.
        rebound = s.rebindings()
        parent = scopes.get(s.full.rpartition(".")[0])
        if parent and isinstance(parent.tree, DEFS[:2]):
            s.enums.update({key: fields for key, fields in parent.enums.items()
                            if key not in rebound and key not in s.args})
        for arg in s.parameters:
            if arg.annotation and arg.arg not in rebound:
                annotation = arg.annotation.value if isinstance(arg.annotation, ast.Subscript) else arg.annotation
                if resolve(s.full, name(annotation)) == "re.Match":
                    s.matches.add(arg.arg)
                # A field must be a closed enum on every possible receiver.
                records = [resolve(s.full, name(t)) for t in alternatives(s, arg.annotation)]
                if records and all(t in enum_fields for t in records):
                    s.enums[arg.arg] = set.intersection(*(enum_fields[t] for t in records))

    def core(s):
        if s.mod == "errand.sites":
            return True
        if s.mod.startswith("local_helper.secretary.") and s.mod.split(".")[2] in SECRETARY_CORE:
            return True
        return any(part in CORE or part.startswith(("kernel_", "authority_", "runtime_", "executor_"))
                   for part in s.mod.split("."))

    reach = {s.full for s in scopes.values() if core(s)}
    edges = defaultdict(set)
    for s in scopes.values():
        for call in s.nodes:
            if not isinstance(call, (ast.Call, ast.Name, ast.Attribute)):
                continue
            target = resolve(s.full, name(call))
            if target in scopes and scopes[target].owner != "<module>":
                edges[s.full].add(target)
        parent = s.full.rpartition(".")[0]
        if s.owner != "<module>" and (isinstance(scopes[parent].tree, DEFS[:2])
                                    or s.owner.endswith((".__init__", ".__call__"))):
            edges[parent].add(s.full)
    queue = deque(reach)
    while queue:
        for target in edges[queue.popleft()] - reach:
            queue.append(target)
            reach.add(target)

    # Carry free-text parameters into statically bound helper functions.
    changed = True
    while changed:
        changed = False
        for s in scopes.values():
            parent = scopes.get(s.full.rpartition(".")[0])
            if parent and isinstance(parent.tree, DEFS[:2]):
                captured = parent.sources.difference(s.sources, s.assignments, s.args)
                if captured:
                    s.sources.update(captured)
                    changed = True
            for subject, case in s.cases:
                for part in text_patterns(case, s.carries(subject)):
                    if isinstance(part, ast.MatchAs) and part.name and part.name not in s.sources:
                        s.sources.add(part.name)
                        changed = True
            for alias, val in s.bindings:
                if alias not in s.fields and s.field_value(val):
                    s.fields.add(alias)
                    changed = True
                if alias not in s.sources and s.carries(val):
                    s.sources.add(alias)
                    changed = True
            for call in s.calls:
                if not edges[s.full]:
                    continue
                dest = scopes.get(resolve(s.full, name(call.func)))
                if dest and dest.owner != "<module>":
                    if call not in s.returned and any(dest.field_value(r) for r in dest.returns):
                        s.returned.add(call)
                        changed = True
                    positional = dest.args[1:] if dest.args[:1] in (["self"], ["cls"]) else dest.args
                    args = list(zip(positional, call.args)) + [(k.arg, k.value) for k in call.keywords if k.arg]
                    for arg, value in args:
                        if arg not in dest.sources and s.carries(value):
                            dest.sources.add(arg)
                            changed = True

    found = set()
    for s in scopes.values():
        strict = s.full in reach
        regex_rule = "CORE_REGEX" if core(s) else "BOUNDARY_REGEX"
        if s.mod == "local_helper.sensitive" and s.owner in {"_said", "_rx", "says_out", "speaks", "forbids"}:
            found.add(s.find(s.tree, "LEGACY_FILTER"))

        parents = {child: parent for parent in s.nodes if not isinstance(parent, DEFS)
                   for child in ast.iter_child_nodes(parent)}

        def constant(value):
            # Resolve local and imported literal containers. Naming alone proves nothing.
            if isinstance(value, (ast.Name, ast.Attribute)):
                ref = resolve(s.full, name(value))
                owner, _, var = ref.rpartition(".")
                if owner in scopes:
                    return scopes[owner].assignments.get(var, value)
                if not owner:
                    return s.assignments.get(var, s.top.assignments.get(var, value))
            return value

        def predicate_receiver(function):
            # resolve() names imports, but a receiver such as body["text"] has no dotted name.
            seen = set()
            while isinstance(function, ast.Name) and function.id not in seen:
                seen.add(function.id)
                function = s.assignments.get(function.id) or constant(function)
            if isinstance(function, ast.Attribute) and function.attr in PREDICATES:
                return function.value

        def loop_terms(node):
            # Only the nearest enclosing binding supplies this loop variable. A previous
            # loop in the same function might have used the same name for another list.
            if isinstance(node, ast.Name):
                child = node
                while parent := parents.get(child):
                    if isinstance(parent, ast.For) and child in parent.body and isinstance(parent.target, ast.Name):
                        if parent.target.id == node.id:
                            return words(constant(parent.iter))
                    child = parent
            return False

        def terms(node):
            return (words(node) or loop_terms(node) or isinstance(node, ast.Name) and (
                    node.id.isupper() or words(s.assignments.get(node.id)) or words(scopes[s.mod].assignments.get(node.id))))

        def selection(site, choices):
            fixed = constant(choices)
            hard = words(fixed) or loop_terms(choices)
            if isinstance(fixed, ast.Dict):
                hard = any(words(constant(k)) for k in fixed.keys if k)
            elif isinstance(fixed, ast.Call) and name(fixed.func) in {"dict", "builtins.dict"}:
                hard = any(k.arg for k in fixed.keywords)
            found.add(s.find(site, "TEXT_GATE" if hard else "REVIEW"))

        def predicate(site, receiver, needle):
            if s.carries(receiver):
                selection(site, needle)
            elif s.carries(needle):
                selection(site, receiver)

        for subject, case in s.cases:
            for part in text_patterns(case, s.carries(subject)):
                if isinstance(part, ast.MatchValue):
                    selection(case, part.value)

        for n in s.nodes:
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitAnd):
                # Require an actual set of free-text values. A bit mask or a set of
                # field names used to project a payload is not text selection.
                for values, choices in ((n.left, n.right), (n.right, n.left)):
                    items = constant(values)
                    if isinstance(items, ast.Set) and any(s.carries(x) for x in items.elts):
                        selection(n, choices)
                        break
            selector = field_key(n)
            if selector is not None and s.carries(selector) and (
                    isinstance(n, ast.Call) or isinstance(n.ctx, ast.Load)):
                # The selector is user text. A plain read of payload["text"] is not a lookup by text.
                selection(n, n.value if isinstance(n, ast.Subscript) else n.func.value)
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for item in n.names:
                    dest = n.module or item.name if isinstance(n, ast.ImportFrom) else item.name
                    ref = resolve(s.full, item.asname or item.name)
                    if strict and (dest.split(".")[0] in REGEX or ref.split(".")[0] in REGEX):
                        found.add(s.find(n, regex_rule))
                    if core(s) and s.full != "local_helper.runtime.configured" and (
                            ref.startswith(("local_helper.agent.", "local_helper.models."))
                            or ref in {"local_helper.agent", "local_helper.models"}):
                        found.add(s.find(n, "CONCRETE_AGENT"))
                    if set((dest + "." + item.name + "." + ref).split(".")) & INTENT:
                        found.add(s.find(n, "INTENT_DEP"))
            if core(s) and isinstance(n, (ast.Name, ast.Attribute)) and isinstance(n.ctx, ast.Load):
                if resolve(s.full, name(n)).split(".")[0] in REGEX:
                    found.add(s.find(n, "CORE_REGEX"))
            if isinstance(n, ast.Call):
                dependencies = []
                target = resolve(s.full, name(n.func), dependencies)
                if target in {"map", "builtins.map"} and len(n.args) >= 2:
                    receiver = predicate_receiver(n.args[0])
                    if receiver is not None and s.carries(receiver):
                        selection(n, n.args[1])
                regex = target.split(".")[0] in REGEX or name(n) in REGEX
                if isinstance(n.func, ast.Attribute) and n.func.attr not in {"match","search","findall","finditer","fullmatch","sub","subn","split"} and isinstance(n.func.value, ast.Call):
                    regex = False
                if target in {"importlib.import_module", "__import__"} and n.args:
                    regex |= literal(n.args[0]).split(".")[0] in REGEX
                if strict and regex:
                    pattern = s.find(n, regex_rule, "".join(map(ast.unparse, dependencies)))
                    receiver = name(n.func).partition(".")[0]
                    found.add(replace(pattern, factory=factories.get(s.mod + "." + receiver)))
                if set(target.split(".")) & INTENT or target in {"errand.orders.held", "local_helper.secretary.rules.bans"}:
                    binding = ast.unparse(scopes[target].tree) if target in scopes else ""
                    if target in scopes:
                        top = scopes[scopes[target].mod]
                        binding += "".join(ast.unparse(top.assignments[k]) for k in sorted(top.assignments)
                                           if k.isupper() and any(key(x) == k for x in scopes[target].nodes))
                    found.add(s.find(n, "INTENT_DEP", binding))
                if name(n.func) in {"__import__", "import_module", "importlib.import_module", "eval", "exec", "getattr"}:
                    found.add(s.find(n, "REVIEW"))
                if ((isinstance(n.func, ast.Attribute) and n.func.attr in STRING_OPS and s.reads(n.func.value))
                        or target.rpartition(".")[2] in STRING_OPS and set(target.split(".")[:-1]) & s.sources):
                    hard = n.args and terms(n.args[0])
                    found.add(s.find(n, "TEXT_GATE" if hard else "REVIEW"))
                elif len(n.args) >= 2 and target.removeprefix("builtins.") in UNBOUND_PREDICATES:
                    predicate(n, n.args[0], n.args[1])
                elif n.args and (receiver := predicate_receiver(n.func)) is not None:
                    predicate(n, receiver, n.args[0])
                if regex and not strict and any(s.reads(x) for x in n.args):
                    patterns = dependencies + [x for x in ast.walk(n.func) if isinstance(x, ast.Call)]
                    simple = bool(n.args and literals(n.args[0])) or any(
                        isinstance(d, ast.Call) and d.args and literals(d.args[0]) for d in patterns)
                    found.add(s.find(n, "TEXT_GATE" if simple else "REVIEW", "".join(map(ast.unparse, dependencies))))
            if isinstance(n, ast.Compare) and s.reads(n):
                if any(isinstance(op, (ast.In, ast.NotIn, ast.Eq, ast.NotEq)) for op in n.ops):
                    if len(n.ops) == 1 and isinstance(n.ops[0], (ast.Eq, ast.NotEq)):
                        # A named parser capture against a constant is ambiguous. If
                        # it is itself testing a second free-text input, keep blocking.
                        pairs = ((n.left, n.comparators[0]), (n.comparators[0], n.left))
                        other = next((b for a, b in pairs if s.captured_field(a)), None)
                        if other is not None:
                            found.add(s.find(n, "TEXT_GATE" if s.reads(other) or terms(other)
                                             and not isinstance(other, ast.Constant) else "REVIEW"))
                            continue
                    # Mapping equality checks the values. A schema's keys alone
                    # are not a list of candidate responses as in membership tests.
                    membership = any(isinstance(op, (ast.In, ast.NotIn)) for op in n.ops)
                    hard = any(any(words(v) for v in x.values) if isinstance(x, ast.Dict) and not membership else terms(x)
                               for x in [n.left, *n.comparators])
                    if membership:
                        hard |= any(terms(x.iter) for x in s.nodes if isinstance(x, ast.comprehension)
                                    and key(x.target) == key(n.left))
                    found.add(s.find(n, "TEXT_GATE" if hard else "REVIEW"))
    for path, source in sources.items():
        if path.endswith((".js", ".mjs", ".cjs", ".ts")):
            found.update(browser(path, source))
    return sorted(found, key=lambda f: (f.path, f.line, f.rule, f.expr))


def browser(path, source):
    """Tripwire for direct JS user-text gates. No JS control-flow or module resolution."""
    names = r"\b(?:question|userText|userInput|user_message|prompt|utterance|said|user\.text)\b"
    methods = r"\.(?:includes|startsWith|endsWith|split|indexOf|match|search)\s*\("
    for number, line in enumerate(source.splitlines(), 1):
        if re.search(names + r"(?:\.\w+\(\))*\s*(?:" + methods + r"|[!=]==?)|\.test\(\s*" + names, line):
            yield Finding(path, number, "<js>", "TEXT_GATE", line.strip())
        elif re.search(methods + "|" + r"\.test\s*\(", line):
            yield Finding(path, number, "<js>", "REVIEW", line.strip())


def sources_at(root):
    paths = [*root.glob("*.py")]
    for folder in root.iterdir():
        if (folder.name.startswith(".") or folder.name in {"tests", "evaluation", "scripts", "docs", "app"}
                or not folder.is_dir() or folder.is_symlink()):
            continue
        paths.extend(p for p in folder.rglob("*") if p.suffix in {".py", ".js", ".mjs", ".cjs", ".ts"}
                     and "node_modules" not in p.parts and not p.is_symlink() and p.is_file())
    sources = {}
    while paths:
        p = paths.pop()
        filename = p.relative_to(root).as_posix()
        if filename in sources or p.is_symlink() or not p.is_file():
            continue
        source = sources[filename] = p.read_text(encoding="utf-8")
        # A production import does not stop being a dependency when moved into
        # scripts/ or another non-production tree.
        if p.suffix == ".py":
            for imp in ast.walk(ast.parse(source, filename)):
                if isinstance(imp, ast.Import):
                    names = [item.name for item in imp.names]
                elif isinstance(imp, ast.ImportFrom) and imp.module:
                    names = [imp.module, *(imp.module + "." + item.name for item in imp.names)]
                else:
                    continue
                for dotted in names:
                    parts = dotted.split(".")
                    if parts[0] in {"tests", "scripts", "evaluation", "app", "docs"}:
                        base = root.joinpath(*parts)
                        paths.extend((base.with_suffix(".py"), base / "__init__.py"))
    return sources


REASONS = {
    "page": "网页状态或风险提示，不作为用户授权",
    "source": "来源、记录号、散列或删除追溯",
    "envelope": "固定帧、请求、展示、提示或模型回执协议",
    "restrict": "旧外发过滤，仅作收紧或本地处理，需独立迁移",
    "privacy": "隐私识别、凭据遮蔽、来源关联或拒绝外发，不能授予权限",
    "memory": "手写文件语法、有效期或逐字出处核验",
    "time": "日期、时间和重复规则语法",
    "policy": "已保存规则的参数、匹配状态及回执",
    "legacy-ban": "历史无结构禁令的保守保护，待逐条迁移",
}


def inspect(root):
    """One reviewed fingerprint admits one expression, never a line range, file or module."""
    guards = defaultdict(list)
    for line in (root / "scripts/boundary_guards.tsv").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        signature, reason = line.split("\t")
        if signature.split()[2] not in {"BOUNDARY_REGEX", "TEXT_GATE", "INTENT_DEP", "LEGACY_FILTER"} or reason not in REASONS:
            raise ValueError(f"invalid guard {line}")
        guards[signature].append(reason)
    errors, review, approved = [], [], []
    sources = sources_at(root)
    if (root / "pyproject.toml").exists():
        errors.extend(Finding(p, 1, "<module>", "MISSING_CORE", p) for p in ANCHORS if p not in sources)
    findings = analyze(sources)
    whole = {(f.path, f.owner) for f in findings if f.rule == "LEGACY_FILTER" and guards.get(f.key)}
    for finding in findings:
        if finding.rule == "REVIEW":
            review.append(finding)
        elif guards.get(finding.key):
            approved.append((finding, REASONS[guards[finding.key].pop()]))
        elif (finding.rule == "BOUNDARY_REGEX" and finding.factory in whole
              and (finding.path, finding.owner) in whole):
            # Both the factory and its consumer matched whole-function guards
            # including constants. List this nested operation for review only.
            review.append(replace(finding, rule="REVIEW"))
        else:
            errors.append(finding)
    return errors, review, approved, [k for k, pending in guards.items() if pending]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", action="store_true", help="include ambiguous or dynamic operations")
    parser.add_argument("--guards", action="store_true", help="include each exact reviewed site and reason")
    opts = parser.parse_args()
    errors, review, approved, stale = inspect(ROOT)
    for item in errors + (review if opts.review else []):
        print(item)
    if opts.guards:
        for f, reason in approved:
            print(f"{f.path}:{f.line} {f.owner} [{f.rule}] {reason}。{f.expr}")
        for key in stale:
            print(f"unused guard {key}")
    print(f"{len(errors)} errors, {len(review)} review, {len(approved)} registered, {len(stale)} unused")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
