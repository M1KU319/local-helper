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
ANCHORS = ("local_helper/secretary/kernel.py", "local_helper/secretary/authority.py", "local_helper/runtime.py",
           "local_helper/execution.py", "local_helper/operations.py", "local_helper/operation_log.py")
CORE = {"kernel", "authority", "runtime", "contracts", "executor", "execution", "operations", "permissions", "submission",
        "operation_log", "tool_schema", "tool_protocol", "tool_api", "mcp_tools", "time_values", "authorization"}
SECRETARY_CORE = {"delegated", "batches", "catalog", "changes", "dependencies", "inputs", "memory_actions", "receipts", "reminders", "session", "watches"}
REGEX = {"re", "regex", "re2", "google_re2", "_sre", "sre_compile"}
INTENT = {"intent", "intents", "intent_classifier", "intent_detector", "semantic_gate", "user_intent",
          "infer_intent", "classify_intent", "detect_intent", "intent_judge"}
TEXT = {"said", "message", "prompt", "instruction", "utterance", "question", "raw", "text", "query",
        "typed", "user_text", "request_text", "user_input", "user_message", "instructions", "prose",
        "userText", "msg", "utter", "user_prompt", "words", "user_said", "raw_text", "sentence",
        "line", "user", "request", "original", "input_text", "utterance_text", "submitted_prompt"}
PREDICATES = {"startswith", "endswith", "__contains__"}
COLLECTION_TESTS = {"count", "index", "intersection", "isdisjoint"}
UNBOUND_PREDICATES = {"operator.contains", "operator.eq", "operator.ne", "operator.__eq__", "operator.__ne__"} | {
    f"str.{method}" for method in PREDICATES}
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


def loop_sources(body):
    """Bind each use to its visible iterable. A comprehension's own input is outside its target binding."""
    parents = {child: n for n in body if not isinstance(n, DEFS) for child in ast.iter_child_nodes(n)}
    names = {n.target.id for n in body if isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension))
             and isinstance(n.target, ast.Name)}
    for use in body:
        if not (isinstance(use, ast.Name) and isinstance(use.ctx, ast.Load) and use.id in names):
            continue
        previous = child = use
        while parent := parents.get(child):
            if isinstance(parent, ast.Lambda) and child is parent.body:
                if any(isinstance(a, ast.arg) and a.arg == use.id for a in ast.iter_child_nodes(parent.args)):
                    break
            if isinstance(parent, (ast.For, ast.AsyncFor)) and child in parent.body:
                visible = [parent]
            elif isinstance(parent, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                visible = parent.generators
                if isinstance(child, ast.comprehension):
                    visible = visible[:visible.index(child) + int(previous in child.ifs)]
            else:
                visible = ()
            binding = next((g for g in reversed(visible) if isinstance(g.target, ast.Name) and g.target.id == use.id), None)
            if binding:
                yield use, binding.iter
                break
            previous, child = child, parent


class Scope:
    """One lexical body. Nested functions and classes are indexed separately by collect()."""

    def __init__(self, path, full, tree):
        self.path, self.full, self.mod = path, full, module(path)
        self.tree = tree
        self.owner = full.removeprefix(self.mod).lstrip(".") or "<module>"
        self.nodes = list(nodes(tree))
        self.iterables = dict(loop_sources(self.nodes))
        self.getters = {}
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
        for node in self.nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self._import(node)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value:
                self._assign(node)
            elif isinstance(node, ast.Call):
                self.calls.append(node)
            elif isinstance(node, ast.Match):
                self.cases.extend((node.subject, case.pattern) for case in node.cases)

    def _import(self, node):
        prefix = ""
        if isinstance(node, ast.ImportFrom):
            if node.level:
                parts = self.mod.split(".")
                cut = node.level - int(self.path.endswith("/__init__.py"))
                prefix = ".".join(parts[:len(parts)-cut]) + "."
            prefix += (node.module + ".") if node.module else ""
        for item in node.names:
            dest = prefix + item.name
            if item.name == "*":
                self.stars.append(dest[:-2])
            else:
                alias = item.asname or item.name.split(".")[0]
                self.symbols[alias] = dest if prefix or item.asname else alias

    def _assign(self, node):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                self.assignments[target.id] = node.value
                self.bindings.append((target.id, node.value))
            elif (isinstance(target, (ast.Tuple, ast.List)) and isinstance(node.value, (ast.Tuple, ast.List))
                  and len(target.elts) == len(node.value.elts)):
                self.bindings.extend((var.id, value) for var, value in zip(target.elts, node.value.elts)
                                     if isinstance(var, ast.Name))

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

    def token_source(self, node):
        """Looping over a mapping or a list of records is not the same as splitting a text value."""
        value = self.iterables.get(node)
        seen = set()
        while isinstance(value, ast.Name) and value.id not in seen:
            seen.add(value.id)
            assignment = self.assignments.get(value.id)
            if assignment is None or (assignment.lineno, assignment.col_offset) >= (value.lineno, value.col_offset):
                return None
            value = assignment
        if (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                and value.func.attr in {"split", "rsplit", "splitlines", "partition", "rpartition"}):
            return value.func.value

    def text_field(self, node):
        if node in self.returned or isinstance(node, ast.Name) and node.id in self.fields:
            return True
        if (origin := self.token_source(node)) is not None and self.field_value(origin):
            return True
        field = self.getters.get(node, field_key(node))
        if field is None and isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.args:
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
        # A heuristic parameter name is enough to inspect a local comparison.
        # Forward tokens through function calls only with explicit field evidence.
        if (origin := self.token_source(node)) is not None and self.carries(origin):
            return True
        return any(self.reads(child) for child in ast.iter_child_nodes(node))

    def find(self, node, rule, binding=""):
        """Pin the original expression and relevant constants. Line numbers are for display only."""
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


def core(scope):
    if scope.mod in {"errand.sites", "errand.controls", "errand.dispatch"}:
        return True
    if scope.mod.startswith("local_helper.secretary.") and scope.mod.split(".")[2] in SECRETARY_CORE:
        return True
    return any(part in CORE or part.startswith(("kernel_", "authority_", "runtime_", "executor_"))
               for part in scope.mod.split("."))


# Symbol resolution is independent of source propagation and of the policy applied to each call.
@dataclass(frozen=True)
class Call:
    target: str
    definitions: tuple[ast.expr, ...]


def alias_target(scope, value):
    """A simple alias, partial or constructor can preserve the callable's identity."""
    if not isinstance(value, ast.Call):
        return name(value)
    imported = scope.symbols.get(name(value.func), "").rsplit(".", 1)[-1]
    if key(value.func) == "partial" and value.args:
        return name(value.args[0])
    if imported == "compile" or key(value.func) in {"getattr", "compile", "import_module", "__import__"}:
        return name(value)
    if isinstance(value.func, ast.Name) and value.func.id[:1].isupper():
        return name(value.func)
    return ""


class Symbols:
    """Index a complete set of parsed modules without importing any of them."""

    def __init__(self, scopes):
        self.scopes = scopes
        self.bindings, self.factories, self.calls = {}, {}, {}
        for scope in scopes.values():
            self._bind(scope)
        for scope in scopes.values():
            self._factories(scope)
        for scope in scopes.values():
            for node in scope.calls:
                definitions = []
                target = self.resolve(scope.full, name(node.func), definitions)
                self.calls[node] = Call(target, tuple(definitions))
        for scope in scopes.values():
            self._getters(scope)

    def _getters(self, scope):
        """Normalize resolved field readers before following aliases, transformations or helper returns."""
        for node in scope.calls:
            if self.calls[node].target in {"dict.get", "builtins.dict.get"} and len(node.args) >= 2:
                scope.getters[node] = node.args[1]
            elif len(node.args) == 1:
                reader = self.constant(scope, node.func)
                if (isinstance(reader, ast.Call) and self.calls[reader].target == "operator.itemgetter"
                        and len(reader.args) == 1):
                    scope.getters[node] = reader.args[0]

    def _bind(self, scope):
        parent = self.scopes.get(scope.full.rpartition(".")[0])
        if parent and isinstance(parent.tree, ast.ClassDef) and scope.args[:1] == ["self"]:
            self.bindings[scope.full + ".self"] = parent.full
        for alias, dest in scope.symbols.items():
            if scope.mod.startswith("errand.") and ("errand." + dest.split(".")[0]) in self.scopes:
                dest = "errand." + dest
            self.bindings[scope.full + "." + alias] = dest
        for alias, expression in scope.assignments.items():
            if ref := alias_target(scope, expression):
                self.bindings[scope.full + "." + alias] = scope.full, ref

    def _qualify(self, where, symbol):
        first = symbol.partition(".")[0]
        while where:
            candidate = where + "." + first
            if candidate in self.bindings or candidate in self.scopes:
                return where + "." + symbol
            if where in self.scopes:
                if first in self.scopes[where].args:
                    return where + "." + symbol
                for source in self.scopes[where].stars:
                    if source in REGEX or source + "." + first in self.bindings:
                        return source + "." + symbol
            where = where.rpartition(".")[0]
        return symbol

    def resolve(self, where, symbol, definitions=None):
        """Follow dotted aliases and re-exports. Stop at a cycle or an unknown prefix."""
        seen = set()
        while symbol:
            symbol = self._qualify(where, symbol)
            where = ""
            prefix = symbol
            while prefix and prefix not in self.bindings:
                prefix = prefix.rpartition(".")[0]
            if not prefix or prefix in seen:
                break
            seen.add(prefix)
            dest = self.bindings[prefix]
            if isinstance(dest, tuple):
                where, dest = dest
                if definitions is not None:
                    definitions.append(self.scopes[where].assignments[prefix.rsplit(".", 1)[1]])
            symbol = dest + symbol[len(prefix):]
        return symbol

    def _factories(self, scope):
        """Recognize a resolved module import or a pattern returned by a local helper."""
        for alias, expr in scope.assignments.items():
            if not isinstance(expr, ast.Call):
                continue
            target = self.resolve(scope.full, name(expr.func))
            qualified = scope.full + "." + alias
            if target in {"importlib.import_module", "__import__"} and expr.args and literal(expr.args[0]):
                self.bindings[qualified] = literal(expr.args[0])
            elif target in self.scopes:
                factory = self.scopes[target]
                for result in factory.returns:
                    value = self.resolve(target, name(result))
                    if value.split(".")[0] in REGEX:
                        self.bindings[qualified] = value
                        self.factories[qualified] = factory.path, factory.owner

    def constant(self, scope, value):
        """Follow literal containers across imports and local aliases."""
        if isinstance(value, (ast.Name, ast.Attribute)):
            ref = self.resolve(scope.full, name(value))
            owner, _, var = ref.rpartition(".")
            if owner in self.scopes:
                return self.scopes[owner].assignments.get(var, value)
            if not owner:
                return scope.assignments.get(var, scope.top.assignments.get(var, value))
        return value


def dependency_graph(symbols):
    """References also matter when the callable is passed as a value."""
    edges = {full: set() for full in symbols.scopes}
    for scope in symbols.scopes.values():
        # A bare type annotation or identity operand cannot invoke a constructor.
        # Keep calls *within* annotations/comparisons and every escaped callable.
        types = {arg.annotation for arg in scope.parameters if isinstance(arg.annotation, ast.Name)}
        for comparison in (n for n in scope.nodes if isinstance(n, ast.Compare)):
            if len(comparison.ops) == 1 and isinstance(comparison.ops[0], (ast.Is, ast.IsNot)):
                types.update(n for n in (comparison.left, comparison.comparators[0]) if isinstance(n, ast.Name))
        for node in scope.nodes:
            if isinstance(node, (ast.Call, ast.Name, ast.Attribute)):
                target = symbols.resolve(scope.full, name(node))
                dest = symbols.scopes.get(target)
                if dest and dest.owner != "<module>":
                    if node in types and isinstance(dest.tree, ast.ClassDef):
                        continue
                    edges[scope.full].add(target)
        parent = scope.full.rpartition(".")[0]
        if scope.owner != "<module>" and (isinstance(symbols.scopes[parent].tree, DEFS[:2])
                                          or scope.owner.endswith((".__init__", ".__call__"))):
            edges[parent].add(scope.full)
    return edges


def reachable(edges, roots):
    reached = set(roots)
    queue = deque(reached)
    while queue:
        for target in edges[queue.popleft()] - reached:
            queue.append(target)
            reached.add(target)
    return reached


# Closed protocol types and free-text origins have separate propagation rules.
def alternatives(symbols, scope, annotation):
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        yield from alternatives(symbols, scope, annotation.left)
        yield from alternatives(symbols, scope, annotation.right)
    elif (isinstance(annotation, ast.Subscript) and isinstance(annotation.slice, ast.Tuple)
          and symbols.resolve(scope.full, name(annotation.value)) == "typing.Union"):
        for member in annotation.slice.elts:
            yield from alternatives(symbols, scope, member)
    else:
        yield annotation


def literal_fields(symbols):
    fields = defaultdict(set)
    for scope in symbols.scopes.values():
        if not isinstance(scope.tree, ast.ClassDef):
            continue
        for field in scope.tree.body:
            if isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name):
                types = alternatives(symbols, scope, field.annotation)
                if all(isinstance(t, ast.Subscript) and symbols.resolve(scope.full, name(t.value)) in
                       {"typing.Literal", "typing_extensions.Literal"} for t in types):
                    fields[scope.full].add(field.target.id)
    return fields


def annotate(symbols):
    """A field must be a closed enum on every receiver and the binding must still be in scope."""
    fields = literal_fields(symbols)
    # collect() visits enclosing functions first, including nested closures.
    for scope in symbols.scopes.values():
        rebound = scope.rebindings()
        parent = symbols.scopes.get(scope.full.rpartition(".")[0])
        if parent and isinstance(parent.tree, DEFS[:2]):
            scope.enums.update({k: v for k, v in parent.enums.items() if k not in rebound and k not in scope.args})
        for arg in scope.parameters:
            if not arg.annotation or arg.arg in rebound:
                continue
            annotation = arg.annotation.value if isinstance(arg.annotation, ast.Subscript) else arg.annotation
            if symbols.resolve(scope.full, name(annotation)) == "re.Match":
                scope.matches.add(arg.arg)
            records = [symbols.resolve(scope.full, name(t)) for t in alternatives(symbols, scope, arg.annotation)]
            if records and all(t in fields for t in records):
                scope.enums[arg.arg] = set.intersection(*(fields[t] for t in records))


def propagate_local(scope, parent):
    """Grow a scope's origins through closures, pattern captures and assignments."""
    if parent and isinstance(parent.tree, DEFS[:2]):
        scope.sources.update(parent.sources.difference(scope.assignments, scope.args))
    for subject, case in scope.cases:
        for part in text_patterns(case, scope.carries(subject)):
            if isinstance(part, ast.MatchAs) and part.name:
                scope.sources.add(part.name)
    for alias, value in scope.bindings:
        if alias not in scope.fields and scope.field_value(value):
            scope.fields.add(alias)
        if alias not in scope.sources and scope.carries(value):
            scope.sources.add(alias)


def propagate_call(caller, call, callee):
    """Forward actual arguments to their parameters and return known field origins to the caller."""
    if call not in caller.returned and any(callee.field_value(r) for r in callee.returns):
        caller.returned.add(call)
    positional = callee.args[1:] if callee.args[:1] in (["self"], ["cls"]) else callee.args
    pairs = list(zip(positional, call.args)) + [(k.arg, k.value) for k in call.keywords if k.arg]
    for arg, value in pairs:
        if arg not in callee.sources and caller.carries(value):
            callee.sources.add(arg)


def trace_sources(symbols, edges):
    """Only add evidence. The finite sets stabilize even if two helpers refer to each other."""
    annotate(symbols)
    scopes = symbols.scopes
    calls = defaultdict(list)
    for scope in scopes.values():
        if edges[scope.full]:
            for call in scope.calls:
                target = scopes.get(symbols.calls[call].target)
                if target and target.owner != "<module>":
                    calls[scope.full].append((call, target))

    previous = -1
    while (size := sum(len(s.sources) + len(s.fields) + len(s.returned) for s in scopes.values())) != previous:
        previous = size
        for scope in scopes.values():
            propagate_local(scope, scopes.get(scope.full.rpartition(".")[0]))
            for call, target in calls.get(scope.full, ()):
                propagate_call(scope, call, target)


# Rule evaluation only consumes the resolved graph and emits findings. No exceptions here.
def regex_call(node, target):
    pattern = target.split(".")[0] in REGEX or name(node) in REGEX
    if (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call)
            and node.func.attr not in {"match", "search", "findall", "finditer", "fullmatch", "sub", "subn", "split"}):
        pattern = False
    if target in {"importlib.import_module", "__import__"} and node.args:
        pattern |= literal(node.args[0]).split(".")[0] in REGEX
    return pattern


def intent_binding(dest):
    if dest is None:
        return ""
    referenced = {key(x) for x in dest.nodes}
    constants = (ast.unparse(v) for k, v in sorted(dest.top.assignments.items()) if k.isupper() and k in referenced)
    return ast.unparse(dest.tree) + "".join(constants)


class DependencyRules:
    """Disallowed dependencies apply to the core and its reachable helpers."""

    def __init__(self, symbols, scope, reached):
        self.symbols, self.scope = symbols, scope
        self.strict = scope.full in reached
        self.core = core(scope)
        self.pattern_rule = "CORE_REGEX" if self.core else "BOUNDARY_REGEX"

    def imports(self, node):
        s = self.scope
        for item in node.names:
            dest = (node.module or item.name) if isinstance(node, ast.ImportFrom) else item.name
            ref = self.symbols.resolve(s.full, item.asname or item.name)
            if self.strict and (dest.split(".")[0] in REGEX or ref.split(".")[0] in REGEX):
                yield s.find(node, self.pattern_rule)
            if self.core and s.full != "local_helper.runtime.configured" and (
                    ref.startswith(("local_helper.agent.", "local_helper.agent_tools.", "local_helper.models."))
                    or ref in {"local_helper.agent", "local_helper.agent_tools", "local_helper.models"}):
                yield s.find(node, "CONCRETE_AGENT")
            if set((dest + "." + item.name + "." + ref).split(".")) & INTENT:
                yield s.find(node, "INTENT_DEP")

    def pattern(self, node, call):
        binding = "".join(map(ast.unparse, call.definitions))
        s = self.scope
        if self.strict:
            receiver = name(node.func).partition(".")[0]
            factory = self.symbols.factories.get(s.mod + "." + receiver)
            yield replace(s.find(node, self.pattern_rule, binding), factory=factory)
        elif any(s.reads(x) for x in node.args):
            patterns = [*call.definitions, *(x for x in ast.walk(node.func) if isinstance(x, ast.Call))]
            simple = bool(node.args and literals(node.args[0])) or any(
                isinstance(d, ast.Call) and d.args and literals(d.args[0]) for d in patterns)
            yield s.find(node, "TEXT_GATE" if simple else "REVIEW", binding)

    def findings(self):
        s = self.scope
        if s.mod == "local_helper.sensitive" and s.owner in {"_said", "_rx", "says_out", "speaks", "forbids"}:
            yield s.find(s.tree, "LEGACY_FILTER")
        for node in s.nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                yield from self.imports(node)
            elif self.core and isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
                if self.symbols.resolve(s.full, name(node)).split(".")[0] in REGEX:
                    yield s.find(node, "CORE_REGEX")
            elif isinstance(node, ast.Call):
                call = self.symbols.calls[node]
                if regex_call(node, call.target):
                    yield from self.pattern(node, call)
                if set(call.target.split(".")) & INTENT or call.target in {
                        "errand.orders.held", "local_helper.secretary.rules.bans"}:
                    yield s.find(node, "INTENT_DEP", intent_binding(self.symbols.scopes.get(call.target)))
                if name(node.func) in {"__import__", "import_module", "importlib.import_module", "eval", "exec", "getattr"}:
                    yield s.find(node, "REVIEW")


class TextRules:
    """Distinguish text used for selection from a value that is only being passed through."""

    def __init__(self, symbols, scope):
        self.symbols, self.scope = symbols, scope

    def predicate_receiver(self, function):
        # Dotted aliases alone lose receivers such as body["text"].
        seen = set()
        while isinstance(function, ast.Name) and function.id not in seen:
            seen.add(function.id)
            function = self.scope.assignments.get(function.id) or self.symbols.constant(self.scope, function)
        if isinstance(function, ast.Attribute) and function.attr in PREDICATES | COLLECTION_TESTS:
            return function.value

    def loop_terms(self, node):
        iterable = self.scope.iterables.get(node)
        return iterable is not None and words(self.symbols.constant(self.scope, iterable))

    def terms(self, node):
        s = self.scope
        return (words(node) or self.loop_terms(node) or isinstance(node, ast.Name) and (
                node.id.isupper() or words(s.assignments.get(node.id)) or words(s.top.assignments.get(node.id))))

    def selection(self, site, choices):
        fixed = self.symbols.constant(self.scope, choices)
        if isinstance(fixed, ast.Dict):
            hard = any(words(self.symbols.constant(self.scope, k)) for k in fixed.keys if k)
        elif isinstance(fixed, ast.Call) and name(fixed.func) in {"dict", "builtins.dict"}:
            hard = any(k.arg for k in fixed.keywords)
        else:
            hard = words(fixed) or self.loop_terms(choices)
        return self.scope.find(site, "TEXT_GATE" if hard else "REVIEW")

    def compare(self, node):
        s = self.scope
        if not s.reads(node) or not any(isinstance(op, (ast.In, ast.NotIn, ast.Eq, ast.NotEq)) for op in node.ops):
            return
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
            # A parser capture is ambiguous unless a second text input or list is tested.
            pairs = ((node.left, node.comparators[0]), (node.comparators[0], node.left))
            other = next((b for a, b in pairs if s.captured_field(a)), None)
            if other is not None:
                hard = s.reads(other) or self.terms(other) and not isinstance(other, ast.Constant)
                yield s.find(node, "TEXT_GATE" if hard else "REVIEW")
                return
        # Mapping equality compares values, membership compares keys.
        membership = any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops)
        hard = any(any(words(v) for v in x.values) if isinstance(x, ast.Dict) and not membership else self.terms(x)
                   for x in [node.left, *node.comparators])
        yield s.find(node, "TEXT_GATE" if hard else "REVIEW")

    def call(self, node):
        s, target = self.scope, self.symbols.calls[node].target
        if target in {"map", "builtins.map"} and len(node.args) >= 2:
            receiver = self.predicate_receiver(node.args[0])
            if receiver is not None and s.carries(receiver):
                yield self.selection(node, node.args[1])
        # A module or function named like an input (e.g. query) is not the receiver.
        member = target.removeprefix(s.full + ".")
        if ((isinstance(node.func, ast.Attribute) and node.func.attr in STRING_OPS and s.reads(node.func.value))
                or member.rpartition(".")[2] in STRING_OPS and set(member.split(".")[:-1]) & s.sources):
            hard = node.args and self.terms(node.args[0])
            yield s.find(node, "TEXT_GATE" if hard else "REVIEW")
            return
        if len(node.args) >= 2 and target.removeprefix("builtins.") in UNBOUND_PREDICATES:
            receiver, needle = node.args[:2]
        elif node.args and (receiver := self.predicate_receiver(node.func)) is not None:
            needle = node.args[0]
        else:
            return
        if s.carries(receiver):
            yield self.selection(node, needle)
        elif s.carries(needle):
            yield self.selection(node, receiver)

    def findings(self):
        s = self.scope
        for subject, case in s.cases:
            for part in text_patterns(case, s.carries(subject)):
                if isinstance(part, ast.MatchValue):
                    yield self.selection(case, part.value)
        for node in s.nodes:
            # A plain read of payload["text"] is not a lookup by text.
            selector = field_key(node)
            if selector is not None and s.carries(selector) and (
                    isinstance(node, ast.Call) or isinstance(node.ctx, ast.Load)):
                yield self.selection(node, node.value if isinstance(node, ast.Subscript) else node.func.value)
            if isinstance(node, ast.Compare):
                yield from self.compare(node)
            elif isinstance(node, ast.Call):
                yield from self.call(node)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitAnd):
                # Require an actual set of free-text values to exclude bit masks and projections.
                for values, choices in ((node.left, node.right), (node.right, node.left)):
                    items = self.symbols.constant(s, values)
                    if isinstance(items, ast.Set) and any(s.carries(x) for x in items.elts):
                        yield self.selection(node, choices)
                        break


def analyze(sources):
    """Raw diagnostics from in-memory files, before any reviewed exceptions."""
    symbols = Symbols(collect({p: text for p, text in sources.items() if p.endswith(".py")}))
    edges = dependency_graph(symbols)
    reached = reachable(edges, (s.full for s in symbols.scopes.values() if core(s)))
    trace_sources(symbols, edges)
    found = set()
    for scope in symbols.scopes.values():
        found.update(DependencyRules(symbols, scope, reached).findings())
        found.update(TextRules(symbols, scope).findings())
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
    "source": "来源、记录号、散列或删除追溯",
    "envelope": "固定帧、请求、展示、提示或模型回执协议",
    "restrict": "旧外发过滤，仅作收紧或本地处理，需独立迁移",
    "privacy": "隐私识别、凭据遮蔽、来源关联或拒绝外发，不能授予权限",
    "memory": "手写文件语法、有效期或逐字出处核验",
    "time": "日期、时间和重复规则语法",
    "policy": "已保存规则的参数、匹配状态及回执",
}


def read_guards(text):
    """Validate the registry separately from deciding whether an entry matches."""
    guards = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        signature, reason = line.split("\t")
        fields = signature.split()
        if (len(fields) != 4 or fields[2] not in {"BOUNDARY_REGEX", "TEXT_GATE", "INTENT_DEP", "LEGACY_FILTER"}
                or reason not in REASONS):
            raise ValueError(f"invalid guard {line}")
        guards.append((signature, reason))
    return guards


def review_findings(findings, registrations):
    """One reviewed fingerprint admits one expression per scan, never a line range or a file."""
    guards = defaultdict(list)
    for signature, reason in registrations:
        guards[signature].append(reason)
    errors, review, approved = [], [], []
    findings = tuple(findings)
    whole = {(f.path, f.owner) for f in findings if f.rule == "LEGACY_FILTER" and guards.get(f.key)}
    for finding in findings:
        if finding.rule == "REVIEW":
            review.append(finding)
        elif guards.get(finding.key):
            approved.append((finding, REASONS[guards[finding.key].pop()]))
        elif (finding.rule == "BOUNDARY_REGEX" and finding.factory in whole
              and (finding.path, finding.owner) in whole):
            # Both factory and consumer matched whole-function guards including constants.
            review.append(replace(finding, rule="REVIEW"))
        else:
            errors.append(finding)
    return errors, review, approved, [k for k, pending in guards.items() if pending]


def inspect(root):
    guards = read_guards((root / "scripts/boundary_guards.tsv").read_text(encoding="utf-8"))
    sources = sources_at(root)
    errors, review, approved, unused = review_findings(analyze(sources), guards)
    if (root / "pyproject.toml").exists():
        errors[:0] = [Finding(p, 1, "<module>", "MISSING_CORE", p) for p in ANCHORS if p not in sources]
    return errors, review, approved, unused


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
